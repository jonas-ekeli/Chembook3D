"""The tools `chembook3d mcp` offers Claude (D91, FR-MCP), each one request to the running
app's API. Their inputs come from the API's own schemas (the app's OpenAPI description, built
in-process), so a tool always takes what its route takes.

Tools come in three kinds: "read" (changes nothing), "write" (changes the investigation, like a
click in the app) and "confirm" (deletes something: the app asks the user first, D91). A write
tool whose go-ahead the user gives in the app itself (`allowed_in_app`, D126), or that changes
only what the page shows (D226), needs no second question in the Claude panel.
Not offered: opening, closing, creating or cloning investigations, sync, opening files with
other programs and app settings. Calculation jobs for cloud sessions (D93) commit and push only
their own job folder. Files on a logged-in SSH server are read in the terminal's current
directory and below (D124), and new files written there once the user allows it in the app
(D126); logging in, deleting and running are not offered.
Structures are built and changed with the Edit structure window's tools as steps (D144), and saved
with set_coordinates.
"""

from dataclasses import dataclass, field
from functools import cache
from typing import Any

from chembook3d.api.live import ACTIONS


@dataclass(frozen=True)
class ToolSpec:
    name: str
    kind: str  # read, write or confirm
    method: str
    path: str  # the route, as in the app's OpenAPI description
    description: str
    exclude: tuple[str, ...] = ()  # body fields the tool does not offer
    help: dict[str, str] = field(default_factory=dict)  # descriptions of its inputs
    # D126: the user's go-ahead is a switch in the app's page; D226: or only the view changes
    allowed_in_app: bool = False
    defaults: dict[str, Any] = field(default_factory=dict)  # inputs the tool fills in when left out
    asked: bool = False  # D225: a read tool the Claude panel still asks about (list_folder)


ID_HELP = "Ids come from list or get tools (or get_selection); they are opaque strings."

# Descriptions of inputs that recur across tools; a tool's own `help` comes first.
FIELD_HELP = {
    "node_id": "Id of a node or free species.",
    "build_id": (
        "A build_structure answer's build_id: its coordinates are used, so no xyz is needed (D148)."
    ),
    "group_id": "Id of a group node.",
    "sub_investigation_id": "Id of a sub-investigation (a box with a canvas of its own, D193).",
    "step_id": "Id of a reaction step.",
    "branch_id": "Id of a branch.",
    "transition_id": "Id of a transition (edge).",
    "species_id": "Id of a free species (a node with kind 'species').",
    "calculation_id": "Id of a calculation.",
    "note_id": "Id of a note pinned to a node.",
    "selectivity_id": "Id of a saved selectivity.",
    "turnover_id": "Id of a saved turnover.",
    "equilibrium_id": "Id of a saved conformer equilibrium.",
    "profile_id": "Id of a steric profile.",
    "energy_profile_id": "Id of a saved energy profile (list_energy_profiles).",
    "set_id": "Id of an alignment set.",
    "source_id": "Id of the edge's start: a node or a group.",
    "target_id": "Id of the edge's end: a node or a group.",
    "label": "Display name.",
    "name": "Display name.",
    "notes": "Plain-text notes.",
    "role": "minimum, transition_state or unspecified.",
    "status": "planned, running_externally, done, failed, rejected or superseded.",
    "kind": "'node' (on the canvas) or 'species' (a free species kept off the canvas).",
    "charge": "Total charge.",
    "multiplicity": "Spin multiplicity (2S+1).",
    "tags": "Free-form tags; the whole list is replaced.",
    "pos_x": "Canvas x position in px.",
    "pos_y": "Canvas y position in px.",
    "colour": "A CSS colour, e.g. '#1f77b4'.",
    "parent_ids": "Ids of the parent branches (lineage); set only as the user says.",
    "level": "Composite level key 'levelId~geometryLevelId' from get_energy_options.",
    "type": "Energy type: E, H, G or G_qh.",
    "energy_type": "Energy type: E, H, G or G_qh.",
    "reference": "Id of the node or group the values are relative to (optional).",
    "reference_id": "Id of the node or group the values are relative to (optional).",
    "source_side": "Side of the start box the arrow leaves from: top, right, bottom or left.",
    "target_side": "Side of the end box the arrow arrives at: top, right, bottom or left.",
    "direction": "'joins' or 'leaves'.",
    "count": "How many of the species join or leave.",
    "temperature": "Kelvin; null uses the investigation's G_qh temperature setting.",
    "token": "The import token returned by import_file.",
    "job_id": "Id of a calculation job (its folder name in jobs/), from create_cloud_job or "
    "list_cloud_jobs.",
    "xyz": "XYZ text: atom count line, comment line, then 'Element x y z' lines in Å.",
    "ids": "All ids in the new order.",
    "node_ids": "Node ids.",
    "member_ids": "Ids of the nodes that become the group's members.",
}


# The import options preview_import and commit_import share (D222: the IRC and scan path ones).
IMPORT_HELP = {
    "duplicate_action": "'attach' to the possible duplicate, or 'new'.",
    "step": "Index of the job step to import when the file holds several.",
    "target_node_id": "The node the file is imported onto; left out, a new node.",
    "irc_part": "Import an IRC output onto its transition state node (target_node_id), as the "
    "IRC window's Import IRC… does (D131): 'path' keeps the file's points as the node's IRC "
    "path; 'end' imports an optimization or frequency job on an end point, with "
    "irc_direction. Left out, the file is imported as an ordinary calculation.",
    "irc_direction": "With irc_part 'end': 'forward' or 'reverse', the side of the path the "
    "end point belongs to.",
    "irc_end": "D268: an optimization or frequency job whose name, up to IRC, is a TS's IRC "
    "file's and whose first or final structure is that IRC's end point goes into that TS's "
    "IRC by itself (the plan's irc_end says so); false imports it as a node of its own.",
    "path_edge_id": "A scan imported as a new node: the transition (edge) the scan was run "
    "for, so its chip shows on that edge (D121, D137).",
    "on_edge_only": "With path_edge_id: true shows the scan only as the chip on its edge, with "
    "no card on the canvas.",
    "canvas_id": "A new node's canvas: a sub-investigation's id, or left out for the main one.",
    "conformer_count": "CREST: how many of the lowest conformers to import.",
    "conformers": "CREST: the conformers to import, by their number in the file from 1.",
}


# D263: what a structure reference of the folder tools is.
STRUCTURE_HELP = (
    "a reference: {node_id} (a node's structure, with its frequency job at that geometry), "
    "{calculation_id, frame?, irc_end?} (its final geometry, or a structure of its file), "
    "{path, step?, frame?, irc_end?} (an output or xyz file on this computer; step as "
    "summarize_file numbers them, frame from 1 with -1 the last, irc_end 'forward' or "
    "'reverse' the last point of that IRC direction) or {xyz} (XYZ text, with charge and "
    "multiplicity if known); label names it in the answer."
)

FIELD_HELP_LEVEL = "Composite level key 'levelId~geometryLevelId' from get_energy_options."

T = ToolSpec

TOOLS: list[ToolSpec] = [
    # ---------- reading ----------
    T(
        "get_selection",
        "read",
        "GET",
        "/api/selection",
        "What the user has selected in the app (nodes, groups, edges, a branch) with names, and "
        "the energy level, type and reference the app shows. Use it whenever the user says "
        "'this', 'these' or 'the selected'.",
    ),
    T(
        "get_investigation",
        "read",
        "GET",
        "/api/investigation",
        "The investigation open in the app (name and folder), or null when none is open.",
    ),
    T(
        "get_overview",
        "read",
        "GET",
        "/api/overview",
        "The resume overview: branches with counts by status, open items (planned, failed or "
        "unfinished work, warnings), recent changes and the reaction steps' notes. A good first "
        "read.",
        help={"since": "Only recent changes from this day on (YYYY-MM-DD)."},
    ),
    T(
        "get_canvas",
        "read",
        "GET",
        "/api/canvas",
        "Everything on the canvas in one answer: nodes (with xyz), free species, steps, branches, "
        "transitions with their free species, groups, pinned notes and sub-investigations. Each "
        "node and group has the canvas_id of the sub-investigation it is drawn in (none: the "
        "main canvas). Can be large; prefer the list and get tools for one kind of record.",
    ),
    T(
        "list_nodes",
        "read",
        "GET",
        "/api/nodes",
        "All nodes and free species: id, label, kind, role, status, charge, multiplicity, "
        "formula, atom count, calculation count, tags, warning codes, step, branch, group. "
        "Coordinates only with include_xyz (large); get_node gives one node's in full. To find "
        "a node by its name use find_nodes (D282).",
        help={
            "include_xyz": "Also each node's XYZ text.",
            "brief": "Leave out notes, canvas places, times and warning messages (D149).",
        },
        defaults={"include_xyz": False, "brief": True},
    ),
    T(
        "get_node",
        "read",
        "GET",
        "/api/nodes/{node_id}",
        "One node: label, kind, role, status, charge, multiplicity, step, branch, group, "
        "formula, xyz, warnings, notes, the node it was derived from.",
    ),
    T(
        "get_node_xyz",
        "read",
        "GET",
        "/api/nodes/{node_id}/xyz",
        "The node's coordinates as an XYZ file text.",
    ),
    T(
        "list_calculations",
        "read",
        "GET",
        "/api/nodes/{node_id}/calculations",
        "The calculations imported on a node: type, program, level of theory, termination, "
        "energies (hartree), thermochemistry, frequencies, the recomputed G_qh correction, "
        "warnings and source file; node_geometry marks the one the node's geometry comes from "
        "(D308).",
    ),
    T(
        "get_calculation",
        "read",
        "GET",
        "/api/calculations/{calculation_id}",
        "One calculation in full.",
    ),
    T(
        "get_vibrational_modes",
        "read",
        "GET",
        "/api/calculations/{calculation_id}/modes",
        "A frequency calculation's normal modes: frequencies (imaginary first in `order`) and "
        "displacements per atom. Large for big molecules.",
    ),
    T(
        "get_calculation_steps",
        "read",
        "GET",
        "/api/calculations/{calculation_id}/steps",
        "Every structure of an optimization or scan (D101), read again from its output file, "
        "as the step movie shows them: per frame its energy (hartree), scan point, whether "
        "the optimizer converged on it and the optimizer's criteria. Use it to see how an "
        "optimization went or where a scan's top is. A scan path (D112) also gives `trim`: "
        "the points taken out, the top the node takes, cuts and suggested spikes (D117). "
        "Frames are numbered from 0 in the list's order; get one frame's coordinates with "
        "get_calculation_step.",
        help={
            "geometry": "Also give every frame's coordinates (large; left out unless asked). "
            "For one structure use get_calculation_step."
        },
        defaults={"geometry": False},
    ),
    T(
        "get_calculation_step",
        "read",
        "GET",
        "/api/calculations/{calculation_id}/steps/{frame}",
        "One structure of a calculation's steps as XYZ text, with its energy and scan point, "
        "for check_structure, build_structure or a new node.",
        help={"frame": "The frame's number in get_calculation_steps, from 0; -1 is the last."},
    ),
    T(
        "use_calculation_step",
        "write",
        "POST",
        "/api/calculations/{calculation_id}/steps/{frame}/use",
        '"Use this structure" of the step movie (D112): the structure `frame` becomes a '
        "node's geometry. On a scan path node (get_calculation_steps says in_place) the node "
        "and its scan take that point's geometry and energy in place; on any other node a "
        "new derived node is made beside it, with no calculations (`derived` true), since a "
        "node with calculations keeps its geometry (ID-4, ID-5). Say which frame and why "
        "before using one that is not the top of a scan.",
        help={"frame": "The frame's number in get_calculation_steps, from 0."},
    ),
    T(
        "preview_scan_trim",
        "read",
        "POST",
        "/api/calculations/{calculation_id}/steps/trim-preview",
        "A scan path as it would be with points taken out or put back (D117), changing "
        "nothing: the points removed, the frame that becomes the top, the barrier over the "
        "first kept point, the gaps a removal leaves with the structural jump across each, "
        "and whether the first or last point would be gone.",
        help={
            "remove": "Scan points to take out, numbered from 1 as `point` in the frames.",
            "restore": "Scan points to put back.",
        },
    ),
    T(
        "trim_scan",
        "write",
        "POST",
        "/api/calculations/{calculation_id}/steps/trim",
        "Take points out of a scan path, or put them back (D117): for points that are not on "
        "the path, such as a spike where the structure jumped. The file is untouched and a "
        "point can always be restored. A node showing the automatic top moves with it "
        "(`moved`). Run preview_scan_trim first and tell the user which points and why.",
        help={
            "remove": "Scan points to take out, numbered from 1 as `point` in the frames.",
            "restore": "Scan points to put back.",
            "geometry": "Also give every frame's coordinates in the answer (large).",
        },
        defaults={"geometry": False},
    ),
    T("list_levels", "read", "GET", "/api/levels", "The levels of theory in the investigation."),
    T(
        "list_custom_names",
        "read",
        "GET",
        "/api/custom-names",
        "The names given to custom basis sets and dispersions.",
    ),
    T(
        "list_custom_bases",
        "read",
        "GET",
        "/api/custom-bases",
        "The saved custom basis sets: name, elements and how many calculations use each.",
    ),
    T(
        "get_custom_basis",
        "read",
        "GET",
        "/api/custom-bases/{basis_id}",
        "One saved custom basis set in full: per element the contraction scheme, every shell "
        "with its exponents and coefficients, the ECP, the Gaussian input text, and the "
        "calculations that use it.",
    ),
    T(
        "list_steps",
        "read",
        "GET",
        "/api/steps",
        "The reaction steps (stages of the mechanism) in order.",
    ),
    T(
        "list_branches",
        "read",
        "GET",
        "/api/branches",
        "The branches with their parents, children, lineage paths and node counts.",
    ),
    T("get_branch", "read", "GET", "/api/branches/{branch_id}", "One branch."),
    T(
        "get_branch_pathway",
        "read",
        "GET",
        "/api/branches/{branch_id}/pathway",
        "The branch's pathway: the node and group ids along it, the choices where it forks, "
        "and whether it closes a catalytic cycle.",
    ),
    T(
        "follow_pathway",
        "read",
        "POST",
        "/api/pathways/extend",
        "Follow outgoing transitions from the last id of `path` while exactly one leads on; "
        "stops at an end, at a fork (listing the choices) or when it returns to a visited node "
        "(a closed cycle). An edge into a group leads to the group; `before` lists the ways in "
        "to the first id, and a choice marked `against` follows its transition backwards. Use "
        "it to build the `paths` of get_energy_profile. Never pick a choice by energy: ask the "
        "user.",
        help={
            "path": "Node and group ids so far, in order (at least one).",
            "branch_id": "Only follow edges within this branch's lineage (optional).",
            "follow": "False lists every way on from the last id without walking (default true).",
            "back": "True grows the pathway at its start instead, along the transitions that "
            "lead in to the first id (default false).",
        },
    ),
    T(
        "list_pathway_alternatives",
        "read",
        "POST",
        "/api/pathways/alternatives",
        "What the step at index `at` of `path` can be swapped for: the nodes and groups that "
        "transitions join to both its neighbours, such as another conformer of its group or "
        "the group itself. Each comes with the pathway the swap gives.",
        help={
            "path": "Node and group ids of the pathway, in order.",
            "at": "Index of the step in `path`, from 0.",
        },
    ),
    T(
        "pathway_placements",
        "read",
        "POST",
        "/api/pathways/placements",
        "Where a node or group fits on each of the given pathways (D314): `after` lists the "
        "ids to add after the last step (the steps between included where the arrows lead "
        "there without a fork), `before` the ids to add before the first step, and `why` says "
        "why it fits neither way. A closed pathway takes nothing. Changes nothing.",
        help={
            "paths": "The pathways: each with `path` (node and group ids, in order) and "
            "optionally its `branch_id`.",
            "node_id": "The node or group to add.",
        },
    ),
    T(
        "list_transitions",
        "read",
        "GET",
        "/api/transitions",
        "All transitions (edges) with their status, sides, the free species that join or leave "
        "on them and balance warnings. `direct` means no TS at either end ('no TS'). "
        "`scan_paths` lists the scan path nodes run on each edge (D121) with `top`, the path's "
        "highest point above its first kept point in hartree at the path's own xTB level: it is "
        "not the edge's barrier and never compares with DFT energies. Long in a big "
        "investigation: for one node's or group's edges use get_neighbours (D282).",
    ),
    T(
        "find_nodes",
        "read",
        "GET",
        "/api/lookup/nodes",
        "Find nodes, free species and groups by name (D282): the id, role, status, group and "
        "calculation count of each whose label is the name, starts with it or holds it "
        "(exact matches first). Case, accents, spaces, dashes and other signs do not matter, "
        "and a Greek letter may be typed spelled out: 'ru pi com bridge' finds "
        "'Ru-π-com-bridge-1'. Use it whenever you have a name and need the id; never ask the "
        "person to select a record you can find by name.",
    ),
    T(
        "get_neighbours",
        "read",
        "GET",
        "/api/lookup/neighbours/{record_id}",
        "A node's or group's edges in a few lines each (D282): per edge its id, direction "
        "('in' or 'out'), status, free species joining or leaving, and the node or group at the "
        "other end with its label and role (through_group: the edge ends at the group this "
        "node is a member of). For a TS node, the minima on its two sides. Use it instead of "
        "list_transitions for one record's edges.",
        help={"record_id": "Id of the node or group (find_nodes finds it by name)."},
    ),
    T(
        "wait_for_jobs",
        "read",
        "GET",
        "/api/claude/wait",
        "Wait (D285): until a local job, cloud session or Saga job you started ends, the person "
        "writes in the panel, or `minutes` are over (1 to 30, default 30); at once when none "
        "runs. Says what ended, what still runs and what to do next. This is the way to wait: "
        "never build a timer of your own (a browser, a loop of checks). The app also looks at "
        "Saga jobs every 30 minutes by itself and, while you work on your own, wakes you when "
        "one ends after you end your turn.",
        help={"minutes": "How long to wait at most, 1 to 30."},
    ),
    T(
        "list_groups",
        "read",
        "GET",
        "/api/groups",
        "The group nodes: members in order, representative, branches in and out, layout.",
    ),
    T("list_notes", "read", "GET", "/api/notes", "All notes pinned to node cards (HTML text)."),
    T(
        "get_history",
        "read",
        "GET",
        "/api/history",
        "The change history, newest first; for one record with `record_id` (a node's includes "
        "its calculations). `source` is 'claude' for your changes.",
        help={"record_id": "Only this record's history.", "limit": "At most this many entries."},
    ),
    T(
        "get_energy_options",
        "read",
        "GET",
        "/api/energies/options",
        "The composite levels energies can be shown at (key and label), the energy types each "
        "has, and the G_qh temperature and cutoff.",
    ),
    T(
        "get_energy_view",
        "read",
        "GET",
        "/api/energies/view",
        "Every node's and group's energy at one composite level and type (hartree, absolute), "
        "ΔX on every edge, and with a reference each node's ΔX from it balanced by the free "
        "species along the route. Missing values come with the reason. A level 'single point // "
        "geometry' (e.g. QZ // DZ: the single point's energy with the thermal correction of the "
        "geometry's frequencies) is an entry of get_energy_options, named by its label. "
        "Results of one structure split over two nodes (e.g. X and X-dft) are joined with "
        "merge_nodes (D262).",
    ),
    T(
        "get_energy_profile",
        "read",
        "POST",
        "/api/energies/profile",
        "Energy profiles of one or more pathways at one composite level and type, relative to "
        "the reference (the first point when none), with the free species balance.",
        exclude=("candidates",),  # A247: what the interface's way buttons would give
        help={
            "paths": "Pathways, each a list of node and group ids in order (see follow_pathway).",
            "unit": "Ignored here; values are hartree.",
        },
    ),
    T(
        "get_energy_table",
        "read",
        "POST",
        "/api/energies/table",
        "The energy table of one or more pathways, formatted exactly as the app shows it.",
        help={
            "paths": "Pathways, each a list of node and group ids in order (see follow_pathway).",
            "unit": "kcal/mol, kJ/mol, eV or hartree; the app's setting when left out.",
        },
    ),
    T(
        "list_selectivities",
        "read",
        "GET",
        "/api/selectivities",
        "The saved selectivities (outcomes and their TS nodes or groups).",
    ),
    T(
        "get_selectivity_result",
        "read",
        "GET",
        "/api/selectivities/{selectivity_id}/result",
        "A selectivity's result as the app computes it: ΔΔG‡ per outcome, predicted ratio, ee "
        "or de, each TS's share, or why it is n/a.",
    ),
    T("list_turnovers", "read", "GET", "/api/turnovers", "The saved turnovers (closed pathways)."),
    T(
        "get_turnover_result",
        "read",
        "GET",
        "/api/turnovers/{turnover_id}/result",
        "A turnover's energetic-span result: TOF, δE, TDTS, TDI, ΔG_r and each point's degree "
        "of TOF control, or why it is n/a.",
    ),
    T(
        "list_conformer_equilibria",
        "read",
        "GET",
        "/api/equilibria",
        "The saved conformer equilibria (conformers and the TSs between them, D171).",
    ),
    T(
        "get_conformer_equilibrium_result",
        "read",
        "GET",
        "/api/equilibria/{equilibrium_id}/result",
        "A conformer equilibrium's result: each conformer's ΔG and population, each TS's "
        "barriers, Eyring rates (1/s) and half-lives from both sides, each set of joined "
        "conformers' relaxation times and time to equilibrium (s), the Curtin–Hammett check "
        "against the next step's TSs, or why it is n/a. Energies are in hartree.",
    ),
    T(
        "list_steric_profiles",
        "read",
        "GET",
        "/api/steric-profiles",
        "The steric profiles (%V_bur settings), each node's atoms and the last results, with "
        "why a result is out of date.",
    ),
    T(
        "get_steric_difference",
        "read",
        "POST",
        "/api/steric-profiles/{profile_id}/difference",
        "The steric map of one node minus that of another in the same steric profile (the "
        "height of the ligand surface over the xy-plane, Å), as a summary: the grid points "
        "both cover, the mean difference over them and over each quadrant (NE is x > 0, y > 0), "
        "and where the first is most above (`highest`) and most below (`lowest`) the second. "
        "Both nodes need z-axis and xz-plane atoms in the profile.",
        help={
            "first_id": "Node id: the map the other is taken from.",
            "second_id": "Node id: the map taken away.",
            "grid": "True also returns the whole grid (x positions and z rows, thousands of "
            "values); usually leave false.",
        },
        defaults={"grid": False},
    ),
    T(
        "list_energy_profiles",
        "read",
        "GET",
        "/api/energy-profiles",
        "The saved energy profiles of the drawer (D190): each a named figure of pathways (node "
        "and group ids in order, the branch, `shown`: drawn on the figure, and `shifts`: steps "
        "moved later along the axis by whole columns with every step after them, D194, and "
        "`colour`: the user's choice or null for the branch's, D195) with its own "
        "`reference_id`, which every pathway in it is relative to (D205; null: the first node "
        "shown; not the node cards' reference). `lost` are its pathways through a node deleted "
        "since: never drawn, the user's to remove. Value them with get_energy_profile, passing "
        "that reference_id; make and change them with create_energy_profile and "
        "update_energy_profile.",
    ),
    T(
        "list_alignment_sets",
        "read",
        "GET",
        "/api/alignment-sets",
        "The named alignment sets: per node the 1-based atoms paired in order.",
    ),
    T(
        "overlay_structures",
        "read",
        "POST",
        "/api/overlay",
        "Place structures on a reference (RMSD fit on all atoms, on chosen atoms, or none) and "
        "return the placed coordinates with RMSDs. Changes nothing.",
        help={
            "align": "'all', 'atoms' (fit on `atoms`) or 'none'.",
            "atoms": "Per node id, 1-based atom numbers paired in order with the reference's.",
            "allow_mirror": "Also try the mirror image.",
        },
    ),
    T(
        "match_atoms",
        "read",
        "POST",
        "/api/atom-match",
        "Match the end structure's atoms to the start's numbering (D113): for each start atom "
        "the end's atom, the bonds that form or break, the fitted RMSD, why the match may be "
        "doubtful, and the end renumbered in the start's order. Changes nothing.",
        help={"pairs": "Pairs fixed by hand, [start atom, end atom], 1-based."},
    ),
    T(
        "measure_nodes",
        "read",
        "POST",
        "/api/measurements",
        "Measure distances, angles, dihedrals and angles between two vectors on many nodes at "
        "once (D151): the nodes given and every member of the groups given, one row per node "
        "with the level of theory and convergence of the optimization its geometry came from, "
        "and per column n, mean, SD, min and max (and per level when the rows mix levels). "
        "Atoms are numbered as each node has them, as `reference_node_id` has them (each node "
        "matched to it), or by a SMARTS pattern per measurement. `level` and `converged_only` "
        "pick nodes by their geometry; `keep` keeps rows by value; `skipped` says why a node "
        "was left out. Changes nothing.",
    ),
    T(
        "build_structure",
        "read",
        "POST",
        "/api/builder/run",
        "Build or change a structure with the app's Edit structure tools (D144), as a list of "
        "steps run in order on a node's coordinates, XYZ text, or nothing (a SMILES or a lone "
        "atom first): set a distance, angle or dihedral, turn about a bond, turn any set of "
        "atoms rigidly about an axis or line up two vectors (D150), add or remove a "
        "bond, change an element, delete, add atoms, fragments, built-in molecules or a SMILES, "
        "add hydrogens, freeze atoms and hold coordinates, and Minimize (RDKit UFF that keeps "
        "metals such as Ru in their shape). Atoms are numbered from 1, as in the answer's XYZ. "
        "Changes nothing: check the answer (each step's message and warnings, metals, close "
        "contacts, electrons), then save it by passing its build_id to set_coordinates (a "
        "derived node when the node has calculations) or create_node; never copy coordinates. "
        "To go on from an answer, pass its build_id. A molecule or SMILES binds to a metal's "
        "open site at `value` Å from its donors, where it has the most room; when no site has "
        "room the step fails and says what is in the way (free a site first rather than forcing "
        "it in for Minimize). The step mirror gives the whole structure's mirror image "
        "(D267, find_gaps' missing_mirror_image). Use this rather than writing new coordinates "
        "yourself.",
    ),
    T(
        "check_structure",
        "read",
        "POST",
        "/api/builder/check",
        "Check a node's structure or XYZ text (D144): formula, atom count, whether the electron "
        "count fits the multiplicity, the distances, angles and dihedrals asked for, each "
        "metal's bonded atoms with distances, and atoms more than two bonds apart closer than "
        "their covalent radii allow (clashes). Each measurement says which atoms setting it "
        "would move (`sides`, and `moves` when `move` is left out). Atoms are numbered from 1. "
        "Changes nothing.",
    ),
    T(
        "draw_structure",
        "read",
        "POST",
        "/api/builder/picture",
        "Draw a SMILES, a build_structure answer (build_id), a node's structure or XYZ text in "
        "2D as a picture you see, with what RDKit made of it: formula, charge and each metal's "
        "bonded atoms (D233). To check a structure you read from a paper's drawing (read_pdf "
        "with images): draw your SMILES, put it beside the page and compare ring by ring and "
        "substituent by substituent; draw the built structure again before saving it. A "
        "structure from a build or node is drawn with bonds as Minimize finds them and no "
        "hydrogens. Changes nothing.",
        help={
            "numbers": "Number the atoms from 1 (for a structure: as build_structure counts "
            "them), to name atoms in the next steps.",
        },
    ),
    T(
        "get_irc",
        "read",
        "GET",
        "/api/nodes/{node_id}/irc",
        "A TS node's IRC (D131, D132), which is never one of its own calculations: the files of "
        "each direction (forward and reverse are the program's labels) with how each ended, the "
        "points' energies relative to the TS and their mass-weighted distance along the path, "
        "each end's connection check against the nodes on the TS's edges (verdict 'connects' "
        "with the node and the RMSD over the reacting atoms, or 'elsewhere' with the nearest), "
        "nodes an optimized end point is the same structure as, and the end points' E, G and "
        "G_qh relative to the TS. Use it to answer whether a TS connects two intermediates.",
        help={"structures": "Also give every point's coordinates (large; usually not needed)."},
    ),
    T(
        "make_irc_end_node",
        "write",
        "POST",
        "/api/nodes/{node_id}/irc/{direction}/node",
        "Make the optimized end point of one direction of a TS node's IRC a node of its own "
        "(Q38): its optimization's file, and the frequency job's, are imported again as a new "
        "node beside the TS, an ordinary import that undo_import undoes. Needs an end-point "
        "optimization in that direction (get_irc lists them). Use it when get_irc says the "
        "end leads 'elsewhere' or to no node yet; refused when a node matches the end point "
        "(the same bonds within 0.5 Å), naming it, unless anyway is true: join the TS to that "
        "node instead. It draws no edge, so connect the new node "
        "yourself where that is what the IRC shows.",
        help={"direction": "'forward' or 'reverse', the program's labels as get_irc gives them."},
    ),
    T(
        "plan_scan_path",
        "read",
        "POST",
        "/api/scan-paths/plan",
        "Check a scan path between two nodes or groups joined by an edge (D114): the atom "
        "match, charge, multiplicity, solvent, and for a TS end the coordinates suggested to "
        "hold. Changes nothing; send_scan_path runs the path on this computer, as the app's "
        "Scan path dialog does.",
    ),
    T(
        "send_scan_path",
        "write",
        "POST",
        "/api/scan-paths/local",
        "Run the scan path between two nodes or groups joined by an edge, as the app's Scan "
        "path dialog does (D114, D226, D318): on this computer by the fixed recipe, with the "
        "same choices as start_local_scan_path (method gfn2 by default, gxtb or mace-omol when "
        "installed). Call plan_scan_path first and show the user what it says: warnings, the "
        "atom match, the charge and multiplicity, and the coordinates held at a TS end. Run it "
        "only when they agree. Answers with the local job (follow it with get_local_job); it "
        "imports by itself as a path node on the edge.",
        help={
            "start_id": "The edge's start: a node, or a group standing for its representative.",
            "end_id": "The edge's end: a node or a group.",
            "held": "Coordinates held at a TS end, each {end: 'start' or 'end', atoms: "
            "[1-based atom numbers]}; the dialog ticks the plan's ts_ends rows marked "
            "suggested.",
        },
    ),
    # ---------- files on a logged-in server such as Saga: read (D124), new ones written (D126)
    T(
        "list_servers",
        "read",
        "GET",
        "/api/server-files",
        "The SSH servers (Saga, ...) the app knows: whether the user is logged in and the "
        "current directory of the server's terminal in the app. Enrolled pilots have a fixed "
        "read scope: on Saga, `pilot_directory`, whatever the terminal's directory; use full "
        "paths inside it, and write new XYZ files in `geometries`. Other servers allow reads "
        "in the current directory and below.",
    ),
    T(
        "prepare_saga_minimum",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/prepare-minimum",
        "The operator's one enrolled test minimum on Saga (the D266 pilot), not a node of the "
        "notebook: for a node use prepare_saga_node_parent (D290). Prepares it using nosub; the "
        "helper selects the verified XYZ, job description and work directory. Returns the "
        "checked Gaussian input and SHA-256. When submission is enrolled, the result also "
        "includes the attempt ID and resources for submit_prepared_job. Repeating recovers the "
        "same preparation.",
    ),
    T(
        "prepare_saga_ts",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/prepare-ts",
        "The operator's one enrolled test TS on Saga (the D266 pilot), not a node of the "
        "notebook: for a node's TS use prepare_saga_node_parent with freeze, then "
        "prepare_ts_from_preoptimization (D290). Prepare the single reviewed TS input and "
        "checkpoint enrolled by the operator on Saga. "
        "Returns the Gaussian input (shortened, D282), parent Slurm receipt, selected mode and "
        "frozen atom pair, checkpoint and output digests, destination, fixed resources and "
        "attempt ID. Use submit_prepared_job for app confirmation. After a submission claim, "
        "get_prepared_job recovers its receipt or reports uncertainty.",
    ),
    T(
        "prepare_saga_node_parent",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/prepare-node",
        "Prepare a parent calculation on Saga for one node of this investigation (D271): the "
        "operator's enrolled project minimum job description runs on an XYZ you wrote in the "
        "pilot's geometries directory, with nosub, in a fresh attempt directory. The helper "
        "checks the input's layout (single points, one optimization, a frequency), the "
        "coordinates against the XYZ and the node's charge "
        "and multiplicity in every step, and with freeze holds up to four bonds, angles or "
        "dihedrals at their starting values in the optimization step (a constrained "
        "pre-optimization, the TS guess; D302). Returns the input (shortened to its start and "
        "route lines, D282), its SHA-256, the attempt and the node request for "
        "submit_prepared_job; with freeze, `frozen` gives each coordinate's value in your "
        "geometry (Å or degrees) and a note on a bond already formed or far apart (D292). "
        "One node request starts at most 2 parents and 2 TS children; pass its request_id for "
        "a second parent of the same node.",
        help={
            "node_id": "The node the calculation is for; its charge and multiplicity are used.",
            "geometry": "File name of the XYZ in the pilot's geometries directory, e.g. "
            "'ts-guess.xyz' (write it first with write_server_file).",
            "freeze": "The coordinates to freeze, 1 to 4, each a list of distinct 1-based atom "
            "numbers of the XYZ: 2 for a bond, 3 for an angle, 4 for a dihedral, e.g. "
            "[[3, 7]] or [[3, 7], [5, 9]]. Freeze the bond that forms or breaks; for a "
            "concerted TS (a [2+2], a pericyclic step) freeze every bond that forms or breaks. "
            "Name each coordinate once; no linear angle, no dihedral with three atoms in a "
            "line. Leave out for an unconstrained minimum (D302).",
            "request_id": "The request_id of an earlier parent for this node; leave out to open "
            "a new node request.",
            "seed": "Where the XYZ came from (D271f), shown in the review and kept with the "
            "results: {source: the frame or calculation you used, or the guess tool you built "
            "it with from the adjacent intermediates; reason: why; calculation_id: optional "
            "seed calculation; neighbour_ids: the adjacent nodes used, if any; atom_mapping: "
            "optional, for each XYZ atom from 1 its number in the neighbours' common "
            "numbering}.",
        },
    ),
    T(
        "prepare_saga_node_scan",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/prepare-scan",
        "Prepare a relaxed scan on Saga for one node of this investigation (D277), when the mode "
        "check found no usable mode or you have no good guess for the length of the bond that "
        "changes, or when a minimum slipped into another structure twice (D280). The operator's "
        "enrolled project minimum job description runs on an XYZ you wrote in the pilot's "
        "geometries directory; the helper checks it as for a parent, adds ModRedundant to the "
        "optimization step, writes the scan and held lines itself and drops the frequency step. "
        "You give fields, never input text. Limits (D277d, A202): at most 10 steps; a bond "
        "0.01-0.10 Å per step and 0.8-4.0 Å at both ends; an angle 1-15° per step and 30-179° at "
        "both ends; a dihedral 1-30° per step and 360° in all. One node request starts at most 2 "
        "scans beside its 2 parents and 2 TS children. Returns the input (shortened, D282), the "
        "scanned coordinate's start and end, the ModRedundant lines, the attempt and the node "
        "request for submit_prepared_job. When it ends, the app imports it into the node as a "
        "scan calculation with no verdict; prepare_saga_scan_top then prepares the TS child from "
        "its top.",
        help={
            "node_id": "The node the scan is for; its charge and multiplicity are used.",
            "geometry": "File name of the XYZ in the pilot's geometries directory, e.g. "
            "'ru-mcb.xyz' (write it first with write_server_file).",
            "scan": "{atoms: 2 atom numbers for a bond, 3 for an angle (the middle one at the "
            "vertex) or 4 for a dihedral, from 1; steps: 1 to 10; step: the signed step size in "
            "Å or degrees, positive to lengthen or open, e.g. 0.025 (3 decimals for a bond, 1 "
            "for an angle or dihedral)}.",
            "hold": "Up to 2 further bonds, angles or dihedrals held at their starting values, "
            "each a list of 2 to 4 atom numbers; none may name the scanned coordinate.",
            "request_id": "The request_id of the node's request when it has one already; leave "
            "out to open a new node request.",
            "seed": "Where the XYZ came from (D271f), as for prepare_saga_node_parent.",
        },
    ),
    T(
        "prepare_saga_scan_top",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{scan_attempt}/prepare-top",
        "Prepare the TS child from the top of a finished Saga relaxed scan (D277b). The helper "
        "reads the scan's own output, never your numbers: each converged point's energy and "
        "structure, splits the scan at sudden drops into a better conformer (the energy falls "
        "while the structure jumps at least 3 times the median of the scan's other steps, "
        "A202, or a step you name with its reason) and takes the highest point between two "
        "lower converged points of one part. All steps of the enrolled TS job "
        "description start from its coordinates. When there is no top, it says how the scan "
        "ends (climbs to its end, falls after a drop, falls from its start) and prepares "
        "nothing. The review shows the curve, the drops and the top. Counts as one of the "
        "request's 2 TS children; when it ends it is verified as other children are, with a "
        "scanned bond as the frozen bond, an angle or dihedral by its change along the mode. "
        "From a scan that still runs (while_running, D303d) only with the person's approval: "
        "the app asks them in its window, also while you work on your own; on approval the "
        "helper snapshots the running output, the scan keeps running, and the top comes from "
        "the snapshot by the same rules; the dialog also offers to stop the scan and salvage "
        "it (D303e), and the person picks. Read the running curve first with "
        "read_saga_node_progress. For a scan stopped to salvage, snapshot 'latest' reads its "
        "salvage snapshot without asking again; for one that timed out past its top, its "
        "time-limit copy (A220).",
        help={
            "scan_attempt": "Attempt ID from prepare_saga_node_scan.",
            "drops": "Steps you see as a sudden drop the helper did not find, each {point: the "
            "converged point after the drop, reason: what you saw in the curve or the "
            "structures}; the energy must fall in that step.",
            "bonds": "As for prepare_ts_from_preoptimization (D272d): further bonds the step "
            "forms or breaks, checked on the imaginary mode when the child ends.",
            "while_running": "true for a scan that is still running and has visibly passed "
            "its top (D303d): asks the person to approve this one exception.",
            "reason": "With while_running: why the top should not wait for the scan to end, "
            "one or two sentences the person reads in the dialog.",
            "choice": "With while_running, only a suggestion: 'keep_running' or 'stop' (stop "
            "and salvage the scan); the person picks in the dialog.",
            "snapshot": "For a scan stopped to salvage (D303e): 'latest' or the name of one of "
            "its salvage snapshots; for a scan stopped at its wall time (A220): 'latest', its "
            "time-limit copy. Read in place of the copied-back output.",
        },
    ),
    T(
        "read_saga_node_progress",
        "read",
        "GET",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/progress",
        "Read the output so far of one of your own running Saga node jobs (D303c), parsed as "
        "a Gaussian output: each step's route and whether it ended, and for a scan its "
        "converged points with their SCF energies, for an optimization its structures and "
        "last energy, with the job's Slurm state. The helper finds the file itself from the "
        "job's wrapper log, under the scratch root the operator enrolled on Saga; it works only "
        "after they ran `saga_prepare.py enroll-scratch PATH` there (there is no tool for "
        "that). Reads in 1 MiB parts, up to 64 MiB. Reads only; do not call it in a loop.",
        help={"attempt": "Attempt ID of the running node job (a scan, parent or TS child)."},
    ),
    T(
        "prepare_saga_scan_next",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{scan_attempt}/prepare-next",
        "Prepare a relaxed scan that follows a finished Saga scan with no top (D277b), with the "
        "same coordinate, step size and held coordinates. 'continue' runs it further outward "
        "from its last converged point, for a scan that climbs to its end; 'reverse' runs it "
        "back toward its start from the first point after its last sudden drop, for a scan "
        "that falls after a drop. The helper reads the point from the scan's own output and "
        "splits the scan at drops as prepare_saga_scan_top does. It is one of the request's 2 "
        "scans and is reviewed and imported as one; prepare_saga_scan_top then reads its top. "
        "A reversal that drops again gives no TS child.",
        help={
            "scan_attempt": "Attempt ID of the finished scan, from prepare_saga_node_scan.",
            "direction": "'continue' or 'reverse', as prepare_saga_scan_top said the scan ends.",
            "steps": "1 to 10 steps for the new scan, within the limits of the first.",
            "drops": "As for prepare_saga_scan_top: sudden drops in the finished scan that the "
            "helper did not find, each {point, reason}.",
            "snapshot": "For a scan stopped to salvage (D303e): 'latest' or the name of one of "
            "its salvage snapshots, read in place of the copied-back output.",
        },
    ),
    T(
        "prepare_gaussian_job",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/prepare",
        "Prepare a Gaussian optimization on the configured local HPC pilot. Select an approved "
        ".jd and .xyz by filename. For a five-step linked minimum, optionally freeze one "
        "distance at its starting value during optimization. Uses one node. Returns the complete "
        "input for review, revision digest and attempt ID. Preparation never submits.",
        help={
            "freeze_distance": "Two distinct 1-based atom indices from the selected XYZ.",
        },
    ),
    T(
        "inspect_preoptimization_modes",
        "read",
        "GET",
        "/api/hpc-jobs/{server_id}/attempts/{parent_attempt}/modes",
        "Read imaginary modes from a finished constrained pre-optimization in this investigation "
        "on the local HPC pilot or a Saga node parent (prepare_saga_node_parent; its log, output "
        "and checkpoint are copied through the pilot's scoped reads). Returns the parent Slurm "
        "receipt, frozen atom pair and mode "
        "projections along that bond, with the SHA-256 of the inspected output. A mode is "
        "eligible when its alignment is at least 0.5 and its bond_share at least 0.25. For a "
        "Saga node parent (D302c) it returns `freeze` and, for each mode, `bonds` (the "
        "evidence on every frozen bond, eligible when that bond meets the floor), "
        "`coordinates` (how each frozen angle or dihedral changes, resolved when above the "
        "printed rounding) and `met_by`: a mode is eligible when it meets the floor on at "
        "least one frozen bond, or, with no frozen bond, changes a frozen angle or dihedral "
        "above the rounding. The floor is necessary, not sufficient: use the intended "
        "elementary step to interpret the motion.",
        help={
            "parent_attempt": "Attempt ID from the constrained prepare_gaussian_job or "
            "prepare_saga_node_parent."
        },
    ),
    T(
        "prepare_ts_from_preoptimization",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{parent_attempt}/prepare-ts",
        "Prepare the local pilot's unconstrained project TS optimization and frequency job from "
        "the selected pre-optimization. Choose an eligible mode from "
        "inspect_preoptimization_modes whose motion fits the intended step, and pass the output "
        "digest from the same inspection. Returns a new attempt, its parent receipt, mode and "
        "checkpoint evidence, and the input (shortened, D282) with requested resources for app "
        "confirmation via submit_prepared_job. For a Saga node parent the helper keeps steps 4 "
        "and 5 of the enrolled project TS job description and stages only the parent's own "
        "copied-back checkpoint; it asks for the nodes, cores and hours the operator set on Saga "
        "(D278), shown in the preview, so leave out cores and hours there.",
        help={
            "cores": "Local pilot only, required there: the job's cores.",
            "hours": "Local pilot only, required there: the job's wall time in hours.",
            "parent_attempt": "Attempt ID from the constrained prepare_gaussian_job or "
            "prepare_saga_node_parent.",
            "mode_index": "The selected one-based mode_index from inspect_preoptimization_modes.",
            "output_sha256": "The 64-character lowercase hex output_sha256 from the same "
            "inspect_preoptimization_modes result.",
            "bonds": "Saga node only (D272d): the other bonds the step forms or breaks, as "
            "[{atoms: [i, j], change: 'forms' or 'breaks'}]. When the child ends, its imaginary "
            "mode must pass the D269 floor on a frozen bond (D302d), and the forming ones must "
            "move "
            "opposite to the breaking ones. With at least two changes named, a further bond "
            "with a change needs only to move that way (bond share 0.1, D273), as a migrating "
            "atom crosses the bond it leaves; one named without a change must pass the floor. "
            "Name the frozen bond too to give its change.",
        },
    ),
    T(
        "get_saga_node_failure",
        "read",
        "GET",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/failure",
        "Say what ended a Saga node job (D272c), from its wrapper log and copied-back output "
        "on Saga: completed, wall_time (stopped at its time limit), wall_time_no_output (the "
        "same, with no output copied home and none in its run directory; without the "
        "scratch root enrolled the helper cannot copy it, A220), cancelled (stopped by the "
        "person: stop the node), node_failure (the computer it ran on failed; whether to run it "
        "again is the person's call), salvaged (stopped to salvage at the person's approval, "
        "D303e: never retried, but the node goes on from its salvage snapshot), unconverged "
        "(the optimization step stopped at its step limit), scf_failure, crash, unknown, running "
        "(or still waiting), or uncertain (no Slurm receipt). Where the log says no end, Slurm's "
        "own state counts. `retry` says whether its one retry is allowed: only after a wall-time "
        "stop or an unconverged optimization (a single point after a wall-time stop), never "
        "for a retry. `copy`: the time-limit copy the helper took of a timed-out job's output "
        "from its run directory (A220); `top`: a scan's top in it, from which the scan top "
        "follows instead of a retry. `follow_up` says what may follow. Status reads only, "
        "but for that one copy.",
        help={"attempt": "Attempt ID of the Saga node parent, TS child or single point."},
    ),
    T(
        "get_saga_budget",
        "read",
        "GET",
        "/api/hpc-jobs/{server_id}/budget",
        "Show the standing budget of Saga node jobs (D272a-b) as the helper counts it on Saga: "
        "core-hours left since the operator last set or renewed it, how many jobs may be in "
        "flight at once and how many are, the operator's renewal command, and `resources`: the "
        "nodes, cores per node and hours each kind of node job (parent, child, sp, scan) is "
        "prepared with now (D278). A job holds its whole allocation (nodes x cores x hours of its "
        "own preparation) while in flight and counts nodes x cores times its elapsed hours, "
        "rounded up, once it ended. Only the operator changes the settings, on Saga, and a "
        "change applies to new preparations only. Chembook's own limit, not the project's "
        "quota. While the person ticked Saga node jobs and a budget is set, submit_prepared_job "
        "of a Saga node attempt goes without the dialog. `budget` is null when none is set. "
        "`paused` is true while the person or the operator paused Saga jobs (D312e): every "
        "submission is refused until they resume, so stop and report it to the person. "
        "Read only; only the operator sets or renews it, on Saga.",
    ),
    T(
        "list_saga_standing_rules",
        "read",
        "GET",
        "/api/saga-rules",
        "List the person's standing rules in this investigation (D306): each approves a "
        "running scan's top past a clear top without the dialog, with its choice (stop or "
        "keep_running), end time, uses and state. Read only; only the person sets or ends one, "
        "in the app.",
    ),
    T(
        "retry_saga_node_job",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/retry",
        "Prepare the one retry of a Saga node job that stopped at its wall time or whose "
        "optimization did not converge (D272c). The helper checks the ending itself and "
        "resubmits the same enrolled job description: a parent from its optimization step's "
        "last point (or its own start, when it stopped before the optimization), with the same "
        "freeze; a TS child from its own copied-back checkpoint at that point; a single point "
        "as it was. Refused after a cancellation, an SCF failure, a crash, without a Slurm "
        "receipt, a second time, for a retry, or once the job description was enrolled again. "
        "A retry is not counted toward the request's limits. Returns the input (shortened) for "
        "submit_prepared_job.",
        help={"attempt": "Attempt ID of the ended job, from get_saga_node_failure."},
    ),
    T(
        "verify_saga_node_result",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/verify",
        "Check a finished Saga node TS child or unconstrained minimum again (D272d-e), from "
        "its output as it is on Saga now; the app checks each one already when it imports it. "
        "A TS is verified when every step ended normally, the optimization converged with "
        "nothing constrained, and exactly one imaginary mode passes the D269 floor on at least "
        "one frozen bond (each frozen bond is reported; with none frozen, it changes a frozen "
        "angle or dihedral above the rounding; D302d), with the bonds named here or at the TS "
        "child forming opposite to those "
        "breaking; a further bond with a change needs only to move that way when two changes "
        "are named (D273), and one named without a change must pass the floor. A minimum "
        "is verified with no imaginary frequency; with "
        "one, displaced_xyz is the geometry moved along it for one more minimum. `changed_bonds` "
        "names the bonds a minimum formed or broke since its work started (D342), a notice that "
        "changes nothing in `verified`; left out when the start cannot be read. The verdict, "
        "with the output's SHA-256, replaces the one recorded on the imported calculations. A "
        "single point (A221) is verified when every step ended normally, the SCF converged, "
        "and its geometry, charge and multiplicity are the node's with a finite negative "
        "energy; spin contamination only warns. A failed one is told to the person, not rerun.",
        help={
            "attempt": "Attempt ID of the TS child, unconstrained parent or single point.",
            "bonds": "Further bonds the step forms or breaks: [{atoms: [i, j], change: "
            "'forms' or 'breaks'}]. They only add checks; the frozen bonds are always checked.",
        },
    ),
    T(
        "prepare_saga_node_sp",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/prepare-sp",
        "Prepare the single point of a verified Saga node TS child or minimum (D272f): the "
        "operator's enrolled single-point job description runs on the geometry stored in the "
        "verified job's own checkpoint, in the node's charge and multiplicity. The app checks "
        "the recorded verdict, that the output is the verified one and that the checkpoint "
        "holds its geometry; the helper checks every step keeps the node's state and moves "
        "nothing. Returns the attempt ID and the input (shortened, D282) for submit_prepared_job; "
        "the attempt stays prepared until submitted (list_saga_node_attempts). A node request "
        "starts "
        "at most 2 single points.",
        help={"attempt": "Attempt ID of the verified TS child or minimum."},
    ),
    T(
        "get_prepared_job",
        "read",
        "GET",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}",
        "Read the state of an enrolled Saga or local HPC pilot attempt, including after a lost "
        "submission reply. A receipt includes the arguments for check_server_job. "
        "For an uncertain attempt reconcile it with the scheduler before any new submission; one "
        "in state submitting may still be under way: ask again in a few minutes.",
    ),
    T(
        "list_saga_node_attempts",
        "read",
        "GET",
        "/api/hpc-jobs/{server_id}/node-attempts",
        "The Saga node attempts prepared for this investigation, or for one node (D282), oldest "
        "first: attempt ID, kind (parent, child, sp, scan), node, request, the attempt it "
        "came from, and state: 'prepared' (never submitted from this app), 'submitted', "
        "'running', how it ended, or 'imported', with the Slurm job ID and any verdict; "
        "'uncertain' or 'rejected' means the submission has no Slurm receipt (never submit it "
        "again; the detail says what is known), 'submitting' that it may still be under way (ask "
        "get_prepared_job again in a few minutes). Before "
        "you prepare a job for a node, look here: submit a prepared one with "
        "submit_prepared_job rather than preparing it again, which uses one more of the node "
        "request's starts. Reads this computer's records only; get_prepared_job asks Saga. "
        "Without node_id, imported attempts are left out (compact=false lists them).",
        defaults={"compact": True},
        help={"node_id": "Only this node's attempts; left out, every node's."},
    ),
    T(
        "read_node_handover",
        "read",
        "GET",
        "/api/nodes/{node_id}/handover",
        "D320b: the node's handover note, in two parts: the app's facts (each Saga attempt with "
        "its Slurm job, state, submission and look times and computer; the node's local jobs) and "
        "the notes you or an agent on another computer wrote (goal, what was tried, what it "
        "waits for, the next step). Read it for each node with open Saga work when you start and "
        "when Work on its own is switched on. note is null when there is none.",
    ),
    T(
        "write_node_handover",
        "write",
        "PUT",
        "/api/nodes/{node_id}/handover",
        "D320b: write your part of the node's handover note, for the next agent, possibly on "
        "another computer. Before you wait for a Saga job or stop, say in a few lines what you "
        "were asked (goal), what you tried, what you wait for (job IDs; what its end decides) "
        "and what to do next. It replaces your earlier text, and any part from the other copy at a "
        "sync conflict: keep what still matters. The app's facts stay. Each part is "
        "at most 1500 characters; relative paths only, no local folder paths.",
        help={
            "goal": "What you were asked to do for this node.",
            "tried": "What you tried and what came of it.",
            "waiting_for": "What you wait for, e.g. the Slurm job IDs and what their end decides.",
            "next_step": "What to do next, and under which condition.",
        },
    ),
    T(
        "import_saga_node_result",
        "write",
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/import",
        "Import a finished Saga node parent or TS child (D271e) into its request's node as an "
        "ordinary calculation. The app copies the attempt's wrapper log and output through "
        "the pilot's scoped reads and refuses unless the log shows this Slurm job completed "
        "with a normally terminated output copied home. The new calculations' notes record "
        "the node request, seed, parent attempt, mode and Slurm IDs. preview true answers "
        "with the ordinary import plan and writes nothing; commit with the same choices. An "
        "attempt imports once. A partial import is refused (D304): if an optimization, TS "
        "optimization or frequency step would not be written, nothing is; `steps_left_out` "
        "lists any other step not written. A request's second minimum takes the node's geometry "
        "from the first when nothing else rests on it, and its second TS child from a first one "
        "that is not a verified TS (D336); not a minimum whose bonds changed from one whose bonds "
        "did not (D345). A TS child or unconstrained "
        "minimum is checked as it imports (D272d-e): `verification` says whether it is "
        "verified and why, and what to do next; for a minimum, `changed_bonds` lists the bonds "
        "formed or broken since its work started (D342), and a verified one with any may be "
        "another structure than the node. "
        "While you work on your own the app imports finished Saga jobs itself.",
        help={
            **{k: IMPORT_HELP[k] for k in ("duplicate_action", "step")},
            "attempt": "Attempt ID from prepare_saga_node_parent or "
            "prepare_ts_from_preoptimization on a Saga node parent.",
            "preview": "true: only the import plan, nothing is written.",
            "create_derived": "Default false: the TS child continues the parent's geometry on "
            "the node. true makes a derived node instead, as an ordinary import does.",
            "basis_names": "A name for each custom basis set the preview lists under `names` "
            "with kind 'basis' and no name: {its key: name}.",
            "dispersion_names": "The same for custom dispersion corrections, kind "
            "'dispersion': {its key: name}.",
        },
    ),
    T(
        "check_server_job",
        "read",
        "GET",
        "/api/server-files/{server_id}/jobs/{job_id}",
        "Check a Saga Gaussian job by its Slurm receipt ID using the logged-in server's "
        "readable files. Returns the last wrapper evidence and, when available, Gaussian "
        "step results. An unknown state may mean the job has not started. A started "
        "record is historical evidence, not a live scheduler query. Never resubmit on "
        "an unknown result. For a cancelled job report any partial results as partial.",
        help={
            "server_id": "Server from list_servers.",
            "job_id": "Numeric Slurm ID from Submitted batch job.",
            "path": "Submission directory or the exact wrapper .log; defaults to the "
            "terminal's current directory. Reads use the existing server file scope.",
        },
    ),
    T(
        "list_server_files",
        "read",
        "GET",
        "/api/server-files/{server_id}/files",
        "List names, types, sizes and modification times in the agent's allowed directory. "
        "Use the enrolled pilot path on Saga.",
        help={
            "server_id": "Id of a logged-in server, from list_servers (e.g. 'saga').",
            "path": "A directory relative to the terminal's current directory (or a full path "
            "under it); empty for the directory itself.",
        },
    ),
    T(
        "read_server_file",
        "read",
        "GET",
        "/api/server-files/{server_id}/read",
        "Read a text file on the server (an output, input, log or job script) with numbered "
        "lines: a page (start, lines), its end (tail) or the lines matching a search with "
        "some lines around each. Outputs can be tens of MB: start with tail or search "
        "(e.g. 'Error termination', 'Normal termination', 'SCF Done', 'Converged?', "
        "'imaginary frequencies'), not with the whole file. At most 2000 lines or 200 kB per "
        "answer.",
        help={
            "server_id": "Id of a logged-in server, from list_servers.",
            "path": "The file, relative to the terminal's current directory or a full path "
            "under it.",
            "start": "First line of the page (1-based); with search, the line to search from.",
            "lines": "Lines in the page (default 400, at most 2000).",
            "tail": "Read the last this many lines instead of a page.",
            "search": "Show the lines containing this text (case-insensitive by default).",
            "regex": "The search is a Python regular expression.",
            "ignore_case": "Ignore upper and lower case in the search (default true).",
            "context": "Lines shown before and after each match (default 2, at most 10).",
            "last": "With search: show the last matches rather than the first (at most 200).",
        },
    ),
    T(
        "summarize_server_file",
        "read",
        "GET",
        "/api/server-files/{server_id}/summary",
        "A Gaussian, ORCA, xTB or CREST output (or an xyz file) on the server read as the "
        "app's Inspect window reads it, without importing it: per job step the route, method, "
        "basis, charge, multiplicity, termination, last SCF energy, whether the optimization "
        "converged, frequencies with the imaginary ones, and every structure's energy and "
        "convergence criteria. The best first look at a job: did it converge, why did it stop, "
        "how many imaginary frequencies. Works on a job still running.",
        help={
            "server_id": "Id of a logged-in server, from list_servers.",
            "path": "The output, relative to the terminal's current directory or a full path "
            "under it.",
        },
    ),
    T(
        "get_server_structure",
        "read",
        "GET",
        "/api/server-files/{server_id}/structure",
        "One structure of an output or xyz file on the server as XYZ text (by default the "
        "last structure of the last step that has any), to look at a geometry or compare it "
        "with a node. Nothing is imported.",
        help={
            "server_id": "Id of a logged-in server, from list_servers.",
            "path": "The file, relative to the terminal's current directory or a full path "
            "under it.",
            "step": "Job step number as summarize_server_file lists it (default: the last with "
            "structures).",
            "frame": "Structure number in the step, 1-based; negative counts from the end "
            "(default -1, the last).",
        },
    ),
    T(
        "import_server_files",
        "write",
        "POST",
        "/api/server-files/{server_id}/import",
        "Copy outputs from the server terminal's current directory (or below) and stage them "
        "for import, as the app's own import from a server does (D225): nothing changes on the "
        "server, and the files keep the server and their path there as their origin. One "
        "path answers with an import plan (then preview_import, commit_import); several "
        "paths of one directory answer with a folder import's plan (then "
        "preview_folder_import, commit_folder_import). Nothing is imported until the commit. "
        "Only when the user asked for these files to be imported.",
        help={
            "server_id": "Id of a logged-in server, from list_servers.",
            "paths": "The outputs, relative to the terminal's current directory or full paths "
            "under it; several must be in one directory.",
            "node_id": "With one path: import onto this node (optional).",
        },
    ),
    T(
        "write_server_file",
        "write",
        "POST",
        "/api/server-files/{server_id}/write",
        "On enrolled Saga, create a new XYZ directly under the pilot's geometries directory; "
        "a bare name such as guess.xyz goes there wherever the terminal is (D290). "
        "On ordinary servers, write a NEW text file in the server terminal's "
        "current directory or a folder below it (new folders are made). Either way only after "
        "the user turned on 'Let Claude add new files on this server' in the app's server "
        "tab (list_servers shows `writes`). An existing file is never replaced, edited or "
        "deleted: to change one, "
        "write a copy named like name_v2.ext with based_on naming the original, show the user "
        "the difference from the answer, and say the original is unchanged. In a Gaussian copy "
        "point %chk (and %oldchk if needed) at the new name. You cannot delete or run anything: "
        "for deleting, give the user an rm command naming each file to copy themselves.",
        help={
            "server_id": "Id of a logged-in server, from list_servers.",
            "path": "The new file, relative to the terminal's current directory (e.g. "
            "'TS1_opt.gjf' or 'conformers/c01.xyz'); no names starting with a dot.",
            "text": "The whole file as text (at most 1 MB); written with LF line endings.",
            "based_on": "For an edited copy: the original file, which stays unchanged; the "
            "answer then shows the difference.",
        },
        allowed_in_app=True,
    ),
    # ---------- archive to long-term storage (D315): plan, script, outputs, report ----------
    T(
        "list_archive_runs",
        "read",
        "GET",
        "/api/archive",
        "The archive folders remembered per server and this investigation's archive runs "
        "(D315), newest first: each run's id, script path and the command to run it, its jobs "
        "and files, how many come from this computer and how many outputs were applied.",
    ),
    T(
        "plan_archive",
        "read",
        "POST",
        "/api/archive/plan",
        "Plan archiving the investigation's outputs from a work cluster to long-term storage "
        "(D315): for each imported output with no archive record its job (siblings name.* and "
        "name_*, the %chk file, a Saga helper job's whole node-<attempt> folder), the archive "
        "folder it goes to (<archive>/<investigation>/<sub-investigation>/.../<group>/<node>/"
        "<job>/), other files of its folder as choices, and warnings (missing, size differs, "
        "links, another server). Outputs imported from this computer go too (their stored "
        "copies). Lists only the folders of the investigation's own outputs; changes nothing. "
        "With `levels` (D316) it plans only the calculations behind the energies at those "
        "levels of theory (each node's single point, frequency job and geometry optimization), "
        "leaving MACE, xTB and pre-optimizations no energy there uses; the answer's `levels` "
        "lists every level with the jobs it would keep and counts.outside_levels the outputs "
        "left out (they stay unarchived for a later run).",
        help={
            "server_id": "The work cluster, from list_servers (e.g. 'saga'); logged in.",
            "location": "The archive folder: a full path the cluster can write (e.g. "
            "'/nird/datapeak/NS1234K') or 'host:/path' on another host reached with the "
            "person's SSH key. Left out: the one remembered for this server.",
            "include": "Full paths from the plan's choices to add.",
            "exclude": "Full paths of planned files to leave out; an output's own path leaves "
            "out its whole job.",
            "levels": "Optional composite level keys (get_energy_options: levelId~geometryLevelId) "
            "to keep only the calculations behind their energies; left out: every output not "
            "archived yet.",
        },
    ),
    T(
        "write_archive_script",
        "write",
        "POST",
        "/api/archive/runs",
        "Plan again and write the plan as one bash script, created as a NEW file in the server "
        "terminal's current folder (D315a), for the person to run there with the command the "
        "answer gives. Only while the person lets Claude add new files on that server "
        "(list_servers shows `writes`); otherwise, or on an enrolled Saga, the answer says to "
        "press Write script in the Archive window. The script copies with rsync "
        "--ignore-existing, never deletes, moves or overwrites anything, and checks every copy's "
        "SHA-256. You never run it: tell the person the command.",
        help={
            "server_id": "As for plan_archive.",
            "location": "As for plan_archive.",
            "include": "As for plan_archive.",
            "exclude": "As for plan_archive.",
            "levels": "As for plan_archive.",
        },
        allowed_in_app=True,
    ),
    T(
        "send_archive_outputs",
        "write",
        "POST",
        "/api/archive/runs/{run_id}/outputs",
        "Send a run's outputs from this computer (D315g: the investigation's stored copies) to "
        "where its script expects them, each as a NEW file: into their job folders when the "
        "archive is a folder the cluster can write, else into a folder beside the script. Only "
        "while the person lets Claude add new files on the server, in the terminal's current "
        "folder and below, and only plain text up to 1 MB; the others are listed under "
        "`refused` for the person's Send outputs button in the Archive window.",
        help={"run_id": "The run's id, from write_archive_script or list_archive_runs."},
        allowed_in_app=True,
    ),
    T(
        "read_archive_report",
        "read",
        "GET",
        "/api/archive/runs/{run_id}/report",
        "Read the newest report the run's script wrote beside itself (D315b) and check it: "
        "which jobs can be applied (every file copied, present or ok with equal SHA-256 sums), "
        "which not and why, and which outputs differ from the copy imported (A229-4). Changes "
        "nothing.",
        help={"run_id": "The run's id, from write_archive_script or list_archive_runs."},
    ),
    T(
        "apply_archive_report",
        "write",
        "POST",
        "/api/archive/runs/{run_id}/apply",
        "Update the original paths from the run's report (D315c): each job whose files all "
        "match by SHA-256 gets the archive as its outputs' origin, an archive record keeping "
        "the old one (shown as 'Was: ...'); one history entry the person can undo. Nothing on "
        "any server changes. Deleting the originals stays the person's own step.",
        help={"run_id": "The run's id, from write_archive_script or list_archive_runs."},
    ),
    T(
        "discard_archive_run",
        "write",
        "POST",
        "/api/archive/runs/{run_id}/discard",
        "Discard an archive run that has no standing archive record (never applied, or every "
        "apply undone), for instance a script the person does not mean to run: its report can "
        "then never be checked or applied, and a new plan takes its outputs again (D317). The "
        "script stays on the server (the app never deletes there), and so do files Send outputs "
        "placed; the answer names the script's path so the person can delete it themselves. "
        "Refused when the run's apply stands: the person undoes it in the history first.",
        help={"run_id": "The run's id, from write_archive_script or list_archive_runs."},
    ),
    T(
        "make_archive_delete_script",
        "write",
        "POST",
        "/api/archive/delete-script/save",
        "Make the script that deletes the originals of archived calculations on a work cluster "
        "(D315d) and save it as a NEW file in the investigation's archive/ folder on this "
        "computer; the answer gives its local path. It lists only files of applied archive runs "
        "whose copies matched by SHA-256, and checks both sums again right before each delete. "
        "It is never sent to a server, and you have no way to send it: tell the person to copy "
        "it to the cluster themselves, run it there first without --delete (it only checks), "
        "and delete only with --delete, typing the word delete when it asks. Never put its text "
        "in a file on a server.",
        help={
            "server_id": "The work cluster, from list_servers or list_archive_runs.",
            "run_id": "One applied run's id (list_archive_runs); left out, every applied run "
            "on that server.",
        },
    ),
    # ---------- changing ----------
    T(
        "create_node",
        "write",
        "POST",
        "/api/nodes",
        "Create a node (or, with kind 'species', a free species), optionally with coordinates "
        "(xyz, or a build_structure answer's build_id, whose charge and multiplicity it takes "
        "when these are not given). A new node is usually 'planned' until calculations are "
        "imported on it. canvas_id puts it inside a sub-investigation (D193).",
        exclude=("view_rotation",),
        help={"canvas_id": "Id of the sub-investigation whose canvas it goes on; none: main."},
    ),
    T(
        "update_node",
        "write",
        "PATCH",
        "/api/nodes/{node_id}",
        "Change a node's label, role, status, charge, multiplicity, tags, notes, step, branch "
        "or position. Only the fields given change. Coordinates: set_coordinates; kind: "
        "set_node_kind.",
        exclude=("xyz", "kind", "view_rotation", "canvas_id", "build_id"),
    ),
    T(
        "renumber_atoms",
        "write",
        "POST",
        "/api/atom-match/save",
        "Save the end node with its atoms in the start node's numbering, as match_atoms matched "
        "them with the same pairs (D243): the end keeps its own coordinates, only the order of "
        "its atoms changes. An end with no calculations is changed in place (its atoms in "
        "alignment sets and steric profiles follow); one with calculations keeps them and a new "
        "derived node is made (the answer says which, ID-5). Check match_atoms' doubts first.",
        help={"pairs": "Pairs fixed by hand, [start atom, end atom], 1-based, as for match_atoms."},
    ),
    T(
        "set_coordinates",
        "write",
        "PUT",
        "/api/nodes/{node_id}/geometry",
        "Set a node's coordinates from XYZ text or a build_structure answer's build_id (D148; "
        "give one). A node with no calculations is changed in "
        "place; a node with calculations keeps its geometry and a new derived node is made "
        "with the new coordinates (the answer says which, ID-5). To remove coordinates use "
        "remove_coordinates.",
    ),
    T(
        "link_scan_path",
        "write",
        "PUT",
        "/api/nodes/{node_id}/path-edge",
        "Show a scan path node (one with an xTB path.xyz or xtbscan.log, a joined scan, or a "
        "Gaussian or ORCA scan, D200) on the edge it was run on, as a chip there (D121), or on "
        "none with edge_id null. on_edge_only true takes its "
        "box off the canvas so the chip stands for it; false puts it back. Nothing is rewired.",
        help={
            "edge_id": "Id of the transition, or null to unlink.",
            "on_edge_only": "true: only the chip shows the path; false: its box is on the canvas.",
        },
    ),
    T(
        "set_node_kind",
        "write",
        "PUT",
        "/api/nodes/{node_id}/kind",
        "Turn a node without edges or group into a free species, or a free species on no edge "
        "into a node (D69).",
    ),
    T(
        "split_node",
        "write",
        "POST",
        "/api/nodes/{node_id}/split",
        "Start new child branches at a node (where the mechanism splits into alternatives).",
        help={"branches": "The new branches, each with a name and optional colour."},
    ),
    T("create_step", "write", "POST", "/api/steps", "Create a reaction step (added last)."),
    T(
        "update_step",
        "write",
        "PATCH",
        "/api/steps/{step_id}",
        "Rename a reaction step or change its notes.",
    ),
    T("reorder_steps", "write", "PUT", "/api/steps/order", "Put the reaction steps in order."),
    T("create_branch", "write", "POST", "/api/branches", "Create a branch."),
    T(
        "update_branch",
        "write",
        "PATCH",
        "/api/branches/{branch_id}",
        "Change a branch's name, colour, status, notes or parents.",
    ),
    T(
        "arrange_branch",
        "write",
        "POST",
        "/api/branches/{branch_id}/arrange",
        "Lay out the branch's nodes on the canvas by reaction step.",
    ),
    T(
        "create_transition",
        "write",
        "POST",
        "/api/transitions",
        "Connect two nodes or groups with a transition (edge), from source to target. "
        "Given no status, it starts done when both ends are done, planned otherwise.",
    ),
    T(
        "update_transition",
        "write",
        "PATCH",
        "/api/transitions/{transition_id}",
        "Change a transition's status, notes or the sides its arrow uses.",
        exclude=("source_id", "target_id"),
    ),
    T(
        "set_transition_species",
        "write",
        "PUT",
        "/api/transitions/{transition_id}/species",
        "A free species joins or leaves on this transition (or change its direction or count), "
        "for the mass balance (D69).",
    ),
    T(
        "remove_transition_species",
        "write",
        "DELETE",
        "/api/transitions/{transition_id}/species/{species_id}",
        "Take a free species off a transition (the species itself stays).",
    ),
    T(
        "create_group",
        "write",
        "POST",
        "/api/groups/reconnect",
        "Make a group node of several nodes (e.g. conformers standing for one point). Members "
        "keep their branch and their edges. The representative is the user's choice.",
        help={
            "label": "The group's name.",
            "outgoing": "Optionally a new outgoing branch {name, colour} whose parents are the "
            "members' branches; leave it out unless the user asks for one (D152).",
        },
    ),
    T(
        "add_group_members",
        "write",
        "POST",
        "/api/groups/{group_id}/members",
        "Add nodes to a group.",
    ),
    T(
        "take_out_of_group",
        "write",
        "DELETE",
        "/api/groups/{group_id}/members/{node_id}",
        "Take a member out of a group; it stays as a node with its calculations, edges and "
        "branch (D88). To delete it instead, use delete_node.",
    ),
    T(
        "reorder_group_members",
        "write",
        "PUT",
        "/api/groups/{group_id}/order",
        "Put a group's members in order (every member layout follows it).",
    ),
    T(
        "update_group",
        "write",
        "PATCH",
        "/api/groups/{group_id}",
        "Change a group's label, notes, step, representative (only as the user says), "
        "outgoing branch, position or layout ('grid', 'vertical' or 'horizontal').",
    ),
    T(
        "create_sub_investigation",
        "write",
        "POST",
        "/api/sub-investigations",
        "Tuck nodes, groups and sub-investigations that are on one canvas into a new "
        "sub-investigation (D193): a box with a canvas of its own for a side mechanism, e.g. a "
        "conformer interconversion. Nothing is deleted and edges stay: an edge to a node inside "
        "is drawn to the box. The box has no energy; pathways go through the real nodes inside.",
        help={
            "label": "The sub-investigation's name.",
            "ids": "Ids of the nodes, groups and sub-investigations that move into it.",
            "face_id": "The node inside whose structure the closed box shows (default: the "
            "first node given).",
            "with_groups": "A group member given alone moves its whole group; set it only "
            "after telling the user.",
            "canvas_id": "Only for an empty box: the sub-investigation it goes in (none: main).",
        },
    ),
    T(
        "list_sub_investigations",
        "read",
        "GET",
        "/api/sub-investigations",
        "The sub-investigations (D193): name, notes, the box it sits in (parent_id), its face, "
        "the chain of boxes from the main canvas (path) and how many nodes, TSs, groups and "
        "sub-investigations it holds at any depth.",
    ),
    T(
        "move_to_sub_investigation",
        "write",
        "POST",
        "/api/sub-investigations/move",
        "Move nodes, groups and sub-investigations onto a sub-investigation's canvas, or back to "
        "the main canvas (target_id left out). Edges stay.",
        help={
            "ids": "Ids of the nodes, groups and sub-investigations to move.",
            "target_id": "Id of the sub-investigation; leave out for the main canvas.",
            "with_groups": "A group member given alone moves its whole group; set it only "
            "after telling the user.",
        },
    ),
    T(
        "update_sub_investigation",
        "write",
        "PATCH",
        "/api/sub-investigations/{sub_investigation_id}",
        "Rename a sub-investigation, change its notes, its face (a node inside it) or the box's "
        "position on its canvas.",
    ),
    T(
        "move_on_canvas",
        "write",
        "PUT",
        "/api/positions",
        "Move nodes, groups and sub-investigation boxes on their canvas.",
        help={"positions": "Per node, group or sub-investigation id, its new {x, y} in px."},
    ),
    T(
        "create_note",
        "write",
        "POST",
        "/api/nodes/{node_id}/notes",
        "Pin a note to a node's card. The text is simple HTML: p, br, b, i, u, s, sub, sup, "
        "ul, ol, li, h1-h4, blockquote, pre, code and links.",
        help={
            "corner": "top-left, top-right, bottom-left or bottom-right.",
            "colour": "yellow, blue, green, pink or grey.",
            "body": "The note's text as simple HTML.",
            "placement": "'corner', or floating with a 'line' to the corner, or 'free'.",
        },
    ),
    T(
        "update_note",
        "write",
        "PATCH",
        "/api/notes/{note_id}",
        "Change a pinned note; only the fields given change. Keep any "
        "<img data-note-image> in the body: they are the note's pictures.",
        help={
            "corner": "top-left, top-right, bottom-left or bottom-right.",
            "colour": "yellow, blue, green, pink or grey.",
            "body": "The note's text as simple HTML.",
            "placement": "'corner', or floating with a 'line' to the corner, or 'free'.",
        },
    ),
    T(
        "update_calculation",
        "write",
        "PATCH",
        "/api/calculations/{calculation_id}",
        "Correct a calculation's level of theory (method, basis, dispersion, solvation) or the "
        "level its geometry came from, or change its notes.",
        help={"geometry_level_id": "Id of the level the geometry was optimised at."},
    ),
    T(
        "update_source_file",
        "write",
        "PATCH",
        "/api/source-files/{source_id}",
        "Correct where an imported file came from (its original name, computer and path).",
        help={"source_id": "Id of the source file (from a calculation's source_file)."},
    ),
    T(
        "import_file",
        "write",
        "POST",
        "/api/imports/from-path",
        "Stage an output file (Gaussian, ORCA, xTB, CREST) from a path on this computer that "
        "the user named, or one that fetch_cloud_job returned, and get the import plan: what "
        "was found, which steps attach to which node, possible duplicates, names needed for "
        "custom basis sets. Nothing is imported until commit_import. Import no other paths.",
        help={
            "path": "Full path of the output file.",
            "node_id": "Attach to this node (optional).",
        },
    ),
    T(
        "preview_import",
        "write",
        "POST",
        "/api/imports/{token}/preview",
        "Recompute a staged import's plan with options (target node, step, duplicate handling, "
        "custom basis and dispersion names, label, role, status, conformers).",
        help=IMPORT_HELP,
        exclude=("replace",),  # D260: only the user picks Replace, in the app
    ),
    T(
        "commit_import",
        "write",
        "POST",
        "/api/imports/{token}/commit",
        "Import a staged file with the options of the last preview; answers with the node and "
        "calculation ids created.",
        help=IMPORT_HELP,
        exclude=("replace",),  # D260: only the user picks Replace, in the app
    ),
    T(
        "cancel_import",
        "write",
        "DELETE",
        "/api/imports/{token}",
        "Drop a staged import (nothing in the investigation changes).",
    ),
    T(
        "list_folder",
        "read",
        "GET",
        "/api/folders",
        "The folders, and with `files` the files, in a folder on this computer: names, paths "
        "and file sizes, never contents (D225). For finding the outputs in a folder the user "
        "named before import_folder, import_file or summarize_file. Look only where the user "
        "pointed you; do not browse the rest of the computer.",
        help={
            "path": "Full path of the folder (left out: the user's home folder).",
            "files": "Also list the files (left out: folders only).",
        },
        asked=True,
    ),
    T(
        "summarize_file",
        "read",
        "GET",
        "/api/local-files/summary",
        "A Gaussian, ORCA, xTB or CREST output (or an xyz file) on this computer read as the "
        "app's Inspect window reads it, without importing it (D225): per job step the route, "
        "method, basis, charge, multiplicity, termination, last SCF energy, whether the "
        "optimization converged, frequencies with the imaginary ones, and every structure's "
        "energy and convergence criteria. For a first look at a file the user named: did it "
        "converge, why did it stop, is it worth importing. Any other kind of file is refused; "
        "a PDF is read with read_pdf.",
        help={"path": "Full path of the output."},
    ),
    T(
        "get_file_structure",
        "read",
        "GET",
        "/api/local-files/structure",
        "One structure of an output or xyz file on this computer as XYZ text (by default the "
        "last structure of the last step that has any). Nothing is imported.",
        help={
            "path": "Full path of the file.",
            "step": "Job step number as summarize_file lists it (default: the last with "
            "structures).",
            "frame": "Structure number in the step, 1-based; negative counts from the end "
            "(default -1, the last).",
        },
    ),
    T(
        "survey_folder",
        "read",
        "GET",
        "/api/folder-survey",
        "Survey every output in a folder on this computer the user named, before importing "
        "anything (D263): per file its program, title and the role the import would suggest, "
        "and per job step the job type, level (a number into `levels`), formula, atoms, "
        "charge, multiplicity, energy, G when it has frequencies, the imaginary frequencies "
        "(or the lowest real ones), convergence, termination and an IRC's directions with "
        "their points. Files ending on the same structure share a `geometry` number (single "
        "points and restarts on an optimization, whatever the atom order); `starts_from` is "
        "the geometry a file's first structure is (a restart or continuation); "
        "`already_imported` and `matches_node` say what the investigation has already. "
        "Nothing is imported or staged. Use it first to build a mechanism from a folder, then "
        "compare_structures and group_structures, then import_folder.",
        help={
            "path": "Full path of the folder.",
            "recursive": "Also read the folders below it (default true).",
        },
    ),
    T(
        "compare_structures",
        "read",
        "POST",
        "/api/structures/compare",
        "Compare two structures whatever their atom order (D263): B's atoms matched onto A's "
        "numbering (`mapping`), the bonds formed and broken from A to B (A181: within 1.2 × "
        "the covalent radii on one side and beyond 1.5 × on the other; weak contacts such as "
        "a metal–olefin one are listed apart), the atom-matched RMSD, the distances that "
        "change most, and whether they are the same molecule or a duplicate. When A or B "
        "has an imaginary frequency (a TS; a node's frequency job at its geometry counts), "
        "the atom pairs its imaginary mode moves, the side of the mode the other lies on, and "
        "whether the bonds that change lie along it. With `ts`: whether that TS links minima "
        "A and B (A184: one to three bonds change, each along its mode, and A and B lie on "
        "opposite sides), as links, does not link or unclear, with the reasons. Changes "
        "nothing.",
        help={
            "a": STRUCTURE_HELP + " A list of them is a sum of species (e.g. catalyst + "
            "substrate against their adduct): placed far apart, charges added.",
            "b": "The other structure or sum of species, as for a.",
            "ts": "A transition state to check against A and B (A184); " + STRUCTURE_HELP,
            "count_weak": "Count weak contacts (between 1.2 × and 1.5 × the covalent radii) "
            "as bond changes too.",
        },
    ),
    T(
        "find_ts_partners",
        "read",
        "POST",
        "/api/structures/ts-partners",
        "Find the minima a transition state links, starting from the TS (D263c, A184, A186): "
        "use it for every TS without an IRC instead of guessing the two minima for "
        "compare_structures. From the TS's imaginary mode (a node's frequency job at its "
        "geometry counts) it predicts the bonds that form and break on each side (`bonds`), "
        "then tests every candidate (by default each true minimum and free species of the "
        "open investigation, leaving out TSs, scan or constrained geometries and imaginary "
        "frequencies (`left_out`), and each sum of one of them with a free species, for a "
        "species that joins or leaves), whatever its atom order: the TS's atoms, its bonds "
        "but for the mode's active pairs (A181), and the side of the mode it lies on. Per side "
        "those holding a geometry at the TS's geometry level, compared at it (other levels "
        "only when a side has none there, marked `other_level`), nearest the TS first "
        "(atom-matched RMSD; for a sum over the larger species; energies are never read), "
        "with level, group and `ref` to pass on; then `check`: "
        "A184's bond check of the best pairs as compare_structures with ts gives it (links, "
        "unclear or does not link, with reasons), and `next`. D267: a mirror image is another "
        "molecule, so a candidate whose match turns a stereocentre into its mirror image is "
        "never one (`other_stereoisomers` counts them); one that fits only reflected is listed "
        "as `mirror_images`, and a side it fits best says `mirror_of` (verdict `mirror image`: "
        "the matching minimum is not in the investigation; find_gaps lists it). Several TSs at "
        "once (A187): "
        '`tss`, or `all_ts` ("unlinked": every TS missing an edge on a side; "all"), '
        "answered in a few lines per TS (the mode's bonds, the nearest candidate per side "
        "with its RMSD, the verdict and why), as many as fit, then `more` with the offset to "
        'call again with; start a build with all_ts "unlinked". Changes nothing.',
        help={
            "ts": "The transition state, " + STRUCTURE_HELP,
            "tss": "Several transition states, each " + STRUCTURE_HELP,
            "all_ts": 'Every TS node: "unlinked" (missing an edge on either side) or '
            '"all". Name ts, tss or all_ts.',
            "offset": "With tss or all_ts: skip this many TSs (the `more` of the last answer).",
            "candidates": "The structures to search instead of the investigation's minima and "
            "free species, each " + STRUCTURE_HELP + " A list of them is a sum of species.",
            "species": "Free species a candidate may be summed with (default: the "
            "investigation's free species; [] for none), each " + STRUCTURE_HELP,
            "top": "How many candidates to list per side (default 3, at most 10).",
        },
    ),
    T(
        "group_structures",
        "read",
        "POST",
        "/api/structures/group",
        "Group structures into isomers (other bonds), conformers (the same bonds, further "
        "apart than the duplicate tolerance) and duplicates (within it), whatever their atom "
        "order (D263): by formula, charge and multiplicity, then by bonds (metal contacts "
        "aside, then matched atom by atom), then by atom-matched RMSD. Gives per formula its "
        "molecules, per molecule its conformers, per conformer its members (index in the "
        "list, label, RMSD to the first), and `near_cut`: pairs that could have gone either "
        "way. D267: mirror images and other stereoisomers are other molecules (a molecule "
        "that is another's mirror image says `mirror_image_of`, that molecule's number in its "
        "formula). A conformer's `runs`: members that each hold an optimization at one "
        "level, separate runs of one structure kept as separate nodes, never merged (A194). "
        "Up to 300 structures. Changes nothing.",
        help={
            "structures": "The structures, each " + STRUCTURE_HELP,
            "all_nodes": "Add every node and free species with coordinates.",
            "count_weak": "Count weak contacts (between 1.2 × and 1.5 × the covalent radii) "
            "as bond differences too.",
        },
    ),
    T(
        "record_reported_energies",
        "write",
        "POST",
        "/api/reported-energies",
        "Keep the relative energies a paper or its supporting information reports on the nodes "
        "they are for (D343c). What a paper reports is never an energy of the app: no profile, "
        "population or warning reads it. Relative values only, never absolute ones. Give each "
        "number exactly as printed, with its page and place; say from_picture when it was read "
        "off a figure. Never estimate a number you cannot read: give printed null and the "
        "reason in note. Record a value on the user's own node too only when compare_structures "
        "or group_structures shows it is the same species as the paper's. One set per "
        "citation, quantity, level and zero. The app looks for each number in the page's text; "
        "check again the ones in not_found. It does not look for those in read_by_eye (from a "
        "figure, or without a file or page): only your reading stands behind them. All or nothing.",
    ),
    T(
        "list_reported_energies",
        "read",
        "GET",
        "/api/reported-energies",
        "The energies papers report, as recorded on nodes (D343c), grouped in sets with their "
        "citation, level and zero, each value with its node, printed number, page and check. "
        "They are never the app's own energies.",
    ),
    T(
        "compare_reported_energies",
        "read",
        "GET",
        "/api/reported-energies/{set_id}/compare",
        "One set of reported energies beside the user's own relative energies (D343e) at one "
        "level, each relative to the same species as zero, in kcal/mol, balanced by the free "
        "species as on the canvas. The two are at different levels: give each with its level, "
        "and do not subtract one from the other or put them in one profile. Changes nothing.",
        help={"set_id": "Id of the set (list_reported_energies)."},
    ),
    T(
        "propose_mechanism",
        "write",
        "POST",
        "/api/mechanism/propose",
        "Propose the edges of a mechanism in one call, in a playground only (D264): each edge "
        "with its confidence and the evidence that settled it, shown to the user as a badge on "
        "the canvas until they Accept, Fix or Reject it; you never accept your own. "
        "Confidence (A184): high from an IRC or a mode-follow whose two ends each match one "
        "structure; medium from the bond check along the mode alone; low from names only or a "
        "gap filled with a MACE guess (D265). Link a TS to the minima on each side; join two "
        "minima only for a step without a TS on purpose; two TSs are refused. An edge already "
        "there in the same direction is updated and opened again, not made twice; one the user "
        "accepted is kept as it is unless your confidence is higher (`kept`). Optionally "
        "put nodes in reaction steps and conformers in groups, by name (made when missing); no "
        "branch is made or changed. All or nothing. The canvas is not laid out: call "
        "tidy_canvas next. D265: an edge that fills a find_gaps hole names it (hole; low "
        "confidence, evidence stored as “Filled by Claude (hole …)”), and filled lists per hole "
        "the nodes you built for it, which become planned “(MACE guess)” nodes; at most 10 "
        "holes are filled in a run, so the 11th is refused.",
    ),
    T(
        "list_proposals",
        "read",
        "GET",
        "/api/proposals",
        "The edges you proposed that the user has not accepted yet (D264), with their "
        "confidence and evidence, and how many are open per confidence: for your summary and "
        "its review list.",
    ),
    T(
        "find_gaps",
        "read",
        "GET",
        "/api/mechanism/gaps",
        "The holes in the mechanism you are building (D265), most useful first, each with a "
        "stable id, its kind, the nodes in it, the bonds that change and a suggested fill: "
        "ts_end (a TS with no edge on a side; what lies there from its finished mode-follow "
        "or its IRC, else only the bonds its mode moves), missing_mirror_image (D267: a TS "
        "side's minimum is the mirror image of a node there is: made exactly by "
        "build_structure's mirror step on that node, then refined), missing_ts (two minima "
        "an edge or the steps' order links, or that nothing joins and that are each other's "
        "nearest conformers (D334), one to three bonds apart, with no TS), "
        "unbalanced (an edge whose sides differ in atoms with no free species to balance them), "
        "missing_intermediate (linked minima more than one step apart) and cycle (the last "
        "minimum of the steps does not give back the first's catalyst). Ordered by "
        "usefulness across kinds (A195: an edge alone, then certain fills, then one TS guess, "
        "then evidence first, then choices), each kind kept in view; `kind` lists one kind "
        "(`offset` while `more`). `weak` holds no real holes (a mode-follow end that "
        "returned to the TS or lies on another TS: a failed follow; both ends on one "
        "structure): flag those, never fill them. A node with a `member_id` is a group: its "
        "edges go to the group's id. A paper's nodes with nothing computed on them are left "
        "out, said in `notes` (D347). Also how many holes you "
        "filled in this run (at most 10). Changes nothing.",
    ),
    T(
        "find_direct_links",
        "read",
        "GET",
        "/api/mechanism/direct-links",
        "Pairs of minima a step with no TS may join (FR-MCP-27, A190), for the steps "
        "find_ts_partners cannot find: `association` (minimum B has the atoms of minimum A and "
        "one free species together, and B's bonds are theirs but for the species' bonds to A's "
        "metal, A181, A193: a bond to another atom of A is a cycloaddition, with a TS; read "
        "as A + species → B, or B → A + species when it leaves), ranked by "
        "the atom-matched RMSD of A against B without the species (`core_rmsd`), with a "
        "suggested confidence (medium when that RMSD is small, else low); and `same_atoms` "
        "(the same atoms, bonds differing only at a metal or not at all: a coordination mode "
        'or conformation change no TS links, "no TS: direct link?", low). A small '
        "closed-shell molecule imported as an ordinary node counts as a species and is named "
        "in `make_species`: make it a free species (set_node_kind) before proposing. Pairs an "
        "edge or one TS already joins, and pairs in one group, are left out; per pair of "
        "molecules (a group counts as its own) only the nearest conformers, `other_pairs` "
        "counting the rest (A193). A paper's nodes are left out, said in `notes` (D347). As "
        "many as fit in about 20,000 characters, then `more` with the offset to call again "
        "with. Changes nothing.",
    ),
    T(
        "read_pdf",
        "read",
        "GET",
        "/api/local-files/pdf",
        "A PDF on this computer, such as a paper or its supporting information the user saved "
        "or one your web fetch saved (D232). Gives the text page by page (the first 20 pages "
        "when none are named) and says which pages have no text layer (a scan or a picture). "
        "With `find` and no `pages`: only the pages a word or a compound's label is on, with "
        "their lines, to go straight to them in a long SI. With `images`: the pages named (at "
        "most 4) as pictures, for structures, schemes and tables; `region` draws a part of one "
        "page larger. Nothing is written. Say the file and page of everything you take from it. "
        "For coordinates printed in it use find_paper_structures; do not copy them yourself.",
        help={
            "path": "Full path of the PDF.",
            "pages": "Pages from 1, as a PDF reader numbers them: '3', '2-5' or '1,4,7-9'.",
            "find": "A word or label to look for, whole and in any case ('24a' finds 24a, not "
            "124a).",
            "images": "Also draw the pages named as PNG pictures (at most 4 pages).",
            "region": "With images and one page: 'left,top,right,bottom' in fractions of the "
            "page from its top left, e.g. '0,0.5,1,1' for the lower half, drawn larger.",
        },
    ),
    T(
        "find_paper_structures",
        "read",
        "GET",
        "/api/papers/structures",
        "The coordinate sets printed in a paper or its supporting information on this computer "
        "(a PDF, an XYZ file or a text file, D343): per set its number, page, the lines printed "
        "above it (label, energies, charge), a guessed label, formula, atom count and doubts, "
        "without the coordinates. Never copy coordinates yourself: make nodes with "
        "create_paper_nodes. A set with doubts must be looked at on its page with read_pdf "
        "before it is taken. About 60 sets an answer, `more` being the next offset. Word files "
        "are not read (save as PDF), archives must be unpacked. Nothing is written.",
        help={
            "path": "Full path of the file.",
            "find": "Only sets with this word or label, whole and in any case, in the lines "
            "above them.",
            "offset": "The `more` of the answer before.",
        },
    ),
    T(
        "create_paper_nodes",
        "write",
        "POST",
        "/api/papers/structures/nodes",
        "Make planned nodes of coordinate sets find_paper_structures listed (D343): the app "
        "reads the coordinates straight from the file, tags each node 'from a paper' and writes "
        "file, page and set in its notes. Charge and multiplicity printed above a set are taken "
        "when not given. A set with doubts needs `anyway`, the reason, after you looked at its "
        "page with read_pdf. All or nothing: any refused entry refuses the call and says every "
        "problem. At most 100 nodes a call; kind 'species' makes a free species.",
        help={"canvas_id": "Id of the sub-investigation whose canvas they go on; none: main."},
    ),
    T(
        "find_crystal_structures",
        "read",
        "GET",
        "/api/crystals/search",
        "Search the Crystallography Open Database (COD), open and free, for crystal "
        "structures (D234): by a paper's DOI (best: the structures of that paper), words such "
        "as a compound's name or an author, a formula, or elements that must be present. "
        "Gives each entry's COD id, formula, name, reference and space group. The search goes "
        "to the COD: use DOIs and words from published papers; search by formula or elements "
        "only when the user asks, since they can describe their unpublished work. The CSD is "
        "not searched (it needs a licence).",
        help={
            "doi": "A paper's DOI, e.g. 10.1021/ja00000a000.",
            "text": "Words in the entry: a compound's name, an author, a title word.",
            "formula": "A formula, e.g. C31H38Cl2N2ORu (as the COD gives it, all atoms).",
            "elements": "Elements that must be present, at most 8, e.g. ['Ru', 'Cl'].",
            "year": "Year of publication.",
        },
    ),
    T(
        "get_crystal_structure",
        "read",
        "POST",
        "/api/crystals/read",
        "A crystal structure as its molecules (D234), from the COD by its id or from a CIF on "
        "this computer: the space group, cell, reference and database codes the CIF gives, "
        "and each distinct molecule (largest with a metal first; solvent and counter-ions "
        "apart) made whole across the cell's edges, with its formula, how many copies the "
        "cell holds, and a build_id. Of disordered parts, part 1 is kept. Save one with "
        "create_node by its build_id and the source in its notes, or go on with "
        "build_structure (add hydrogens when it says there are none). The charge is not in a "
        "CIF: ask or work it out. No energy comes with it.",
    ),
    T(
        "import_folder",
        "write",
        "POST",
        "/api/batch-imports",
        "Read every output in a folder on this computer that the user named and get the "
        "proposed import of all of them at once (D97), as the app's Import, Folder does: one "
        "row per file with what it is, the node it would go onto or make (files of one "
        "structure are put together), duplicates and what blocks it. Nothing is imported "
        "until commit_folder_import. Show the user the rows that need a choice.",
        help={
            "folder": "Full path of the folder.",
            "recursive": "Also read the folders below it (default true).",
        },
    ),
    T(
        "preview_folder_import",
        "write",
        "POST",
        "/api/batch-imports/{token}/preview",
        "Recompute a folder import's plan with choices; nothing is imported.",
        help={
            "token": "The plan's token, from import_folder or import_server_files.",
            "rows": "Choices per file, keyed by the row's `id` in the plan: {included: false "
            "to leave it out, target: 'auto', 'new', 'node:<node id>' or 'file:<row id>' (the "
            "node that file makes), duplicate_action: 'attach' or 'new' for a possible "
            "duplicate, label: a new node's name, basis: this file's basis set if it names "
            "none}.",
            "basis_names": "Names for custom basis sets the plan asks about, by its key.",
            "dispersion_names": "Names for custom dispersion corrections, by the plan's key.",
            "missing_basis": "The basis set for every file that names none (D104).",
            "origin_device": "The computer the files came from (left out: this one).",
            "suffixes": "Endings of file names that mark a second job of the same structure "
            "(such as _sp), which the user confirmed.",
            "canvas_id": "A sub-investigation's id: new nodes go on its canvas (D193).",
        },
    ),
    T(
        "commit_folder_import",
        "write",
        "POST",
        "/api/batch-imports/{token}/commit",
        "Import a folder import's files with these choices (give the same as in the last "
        "preview); answers with what each file became. undo_import undoes one file's import.",
        help={"token": "The plan's token, from import_folder or import_server_files."},
    ),
    T(
        "cancel_folder_import",
        "write",
        "DELETE",
        "/api/batch-imports/{token}",
        "Drop a folder import's staged files (nothing in the investigation changes).",
    ),
    # ---------- the open page (D226): what only it can do, done by a tab the user has open ----
    T(
        "tidy_canvas",
        "write",
        "POST",
        "/api/page/tidy",
        "Tidy the canvas the app's page shows, as its Tidy menu does (D199, D207, D208): "
        "'columns' puts each reaction step in a column, 'springs' lays the cards out afresh "
        "with arrows of about one length and turns the arrow ends to face each other, "
        "'settle' does that starting from where the cards are. It moves every card on the "
        "open canvas (open another with open_canvas first), so do it when the user asks or "
        "after you added many nodes; undo_tidy puts them back. Answers with how many cards "
        "moved. Needs the app open in a browser tab.",
    ),
    T(
        "undo_tidy",
        "write",
        "POST",
        "/api/page/tidy/undo",
        "Put the cards back where they were before the last Tidy, as the page's Undo tidy "
        "does. Refused once a card was dragged or another canvas opened since.",
    ),
    T(
        "open_groups",
        "write",
        "POST",
        "/api/page/groups",
        "Expand or collapse groups on the app's page (D210): every group on the canvas shown, "
        "or the groups and sub-investigation boxes named in `ids`. Changes only what the page "
        "shows.",
        allowed_in_app=True,
    ),
    T(
        "show_in_app",
        "write",
        "POST",
        "/api/page/show",
        "Select a node, group, sub-investigation, edge or branch on the app's page and bring "
        "it into view, opening its canvas if needed, so the user sees what you are talking "
        "about; with no id, fit the whole canvas in the window. Changes only what the page "
        "shows.",
        allowed_in_app=True,
    ),
    T(
        "open_canvas",
        "write",
        "POST",
        "/api/page/canvas",
        "Open a sub-investigation's canvas on the app's page, or the main canvas when sub_id "
        "is left out (D193). Changes only what the page shows.",
        allowed_in_app=True,
    ),
    T(
        "set_view",
        "write",
        "POST",
        "/api/page/view",
        "Change what the app's page shows, as the user would with its view controls: what the "
        "cards show (mode), the level of theory, energy type and reference the canvas "
        "energies use, energies on arrows, and the 'Profile and table' drawer (open or "
        "closed, its tab, the saved energy profile open in it). Only what you give changes. "
        "Nothing in the investigation changes; get_selection reads the view back.",
        allowed_in_app=True,
        help={"level": FIELD_HELP_LEVEL},
    ),
    T(
        "save_canvas_image",
        "write",
        "POST",
        "/api/page/canvas-image",
        "Have the app's page draw its canvas as an image, as its Export menu does (the whole "
        "open canvas or what the window shows, PNG or SVG, in the view the page shows), and "
        "save it as a new file in the investigation's `exports` folder; answers with the "
        "file's path there. Set the view first (set_view, open_groups, open_canvas). Needs "
        "the app open in a browser tab.",
    ),
    T(
        "save_profile_image",
        "write",
        "POST",
        "/api/page/profile-image",
        "Have the app's page draw an energy profile as its drawer's Export does (the ticked "
        "pathways of a saved profile, in the profile style, at the level and energy type the "
        "page shows; SVG or PNG) and save it as a new file in the investigation's `exports` "
        "folder; answers with the file's path there. Without profile_id it draws the profile "
        "open in the drawer. Needs the app open in a browser tab.",
        help={"profile_id": "Id of a saved energy profile, from list_energy_profiles."},
    ),
    T(
        "save_read_only_copy",
        "write",
        "POST",
        "/api/snapshot/save",
        "Save the read-only copy of the investigation (one self-contained HTML file to share, "
        "D79) as a new file in the investigation's `exports` folder, in the view the "
        "investigation remembers; answers with the file's path there. With profile_id its "
        "drawer shows that saved profile's ticked pathways, otherwise one pathway per "
        "branch. It holds every structure and energy, and it names each imported file's device "
        "and original path unless include_origins is false, so tell the user where it is and "
        "let them decide who gets it.",
        help={
            "profile_id": "Id of a saved energy profile, from list_energy_profiles.",
            "include_origins": "Name each imported file's device and original path (default "
            "true); false leaves them out.",
        },
    ),
    # ---------- calculations in Claude Code cloud sessions (D93, D318: CREST only) ----------
    T(
        "list_cloud_jobs",
        "read",
        "GET",
        "/api/jobs",
        "The cloud jobs of this investigation (folders in jobs/), as recorded on this "
        "computer: name, kind, state, cloud session link. Since D318 a new one is only a CREST "
        "conformer search; jobs made before (xTB, scan paths) stay listed and their results "
        "import, but cannot be started again. get_cloud_job tells where each stands.",
    ),
    T(
        "get_cloud_job",
        "read",
        "GET",
        "/api/jobs/{job_id}",
        "Where a calculation job stands: draft, starting, waiting_for_answer (the user answers "
        "Claude Code's question in the Claude panel; `wait` waits for that), launch_failed "
        "(with what Claude Code said or showed and what the user can do; start it again "
        "afterwards), running, "
        "finished (its result.json is on GitHub: status, summary, outputs) or fetched. Checks "
        "GitHub for the result first. With `wait`, keeps checking for up to that many seconds "
        "until the result is there; call again to keep waiting.",
        help={
            "refresh": "Check GitHub for the result (default true).",
            "wait": "Seconds to keep checking until the result is there (0 to 300).",
        },
    ),
    T(
        "create_cloud_job",
        "write",
        "POST",
        "/api/jobs",
        "Refused since D318 (FR-CLOUD-16): a Claude Code cloud session runs only a CREST conformer "
        "search, which start_conformer_search writes (where cloud; plan_conformer_search first). "
        "Free-form xTB jobs end: run an optimization, TS search, scan or frequencies on this "
        "computer (start_local_refine, start_local_ts_guess and the other start_local_* "
        "tools), and a scan path with send_scan_path (the recipe, on this computer). The "
        "answer says so.",
        help={
            "nodes": "Nodes whose coordinates go in, each {node_id, file (optional name)}.",
            "files": "Other text inputs, each {name, content}; e.g. an xcontrol file.",
        },
    ),
    T(
        "start_cloud_job",
        "write",
        "POST",
        "/api/jobs/{job_id}/start",
        "Start a CREST conformer search job (start_conformer_search with start false made it) in a "
        "Claude Code cloud session on the user's account; a job made before D318 is refused with "
        "the reason, as it cannot be started again. Commits only the job "
        "folder (and the cloud setup files in .claude/), pushes it to the investigation's "
        "GitHub repository and runs `claude --cloud` (in auto mode, so the session runs to the "
        "end). Answers with the session link for the user, who can follow or steer it on "
        "claude.ai. When Claude Code first asks something (status waiting_for_answer, its "
        "screen in `question`, e.g. whether it may trust the investigation folder), the user "
        "answers it in the box the app shows at the top of the Claude panel; then call "
        "get_cloud_job with `wait` for the session link. Needs the investigation linked to "
        "GitHub. Only start a job the user agreed to.",
    ),
    T(
        "message_cloud_job",
        "write",
        "POST",
        "/api/jobs/{job_id}/message",
        "Send a message to a started job's cloud session, as the user would type it on "
        "claude.ai: for example to ask it to push its results again once the user has "
        "installed the Claude GitHub App on the investigation's repository, or to correct "
        "something the user asked for. Say what you will send before sending it.",
    ),
    T(
        "fetch_cloud_job",
        "write",
        "POST",
        "/api/jobs/{job_id}/fetch",
        "Copy a finished job's outputs and result.json from the branch the cloud session "
        "pushed into the job folder on this computer. Answers with the local paths: import "
        "them with import_file and commit_import, or read a structure and set_coordinates on "
        "the node the user names. Report anything listed in changed_outside_job to the user.",
    ),
    # ---------- calculations on this computer (D213) ----------
    T(
        "get_local_tools",
        "read",
        "GET",
        "/api/local/tools",
        "What this computer can run (D222): whether the local tools are installed and current "
        "(with their versions, and an install under way), whether the optional g-xTB is "
        "installed, the cores and memory a job may use, and `methods`: the methods "
        "start_local_refine takes here. With `atoms` (a structure's atom count) each method "
        "carries a time estimate on this computer. `crest` (D318) says whether CREST conformer "
        "searches run here, per level (GFN2-xTB, g-xTB) with the reason when one does not. "
        "Call it before the first local job of a "
        "conversation: when the tools are not installed, tell the user to install them in "
        "Settings, Local calculations (you cannot); a CREST conformer search can run in a cloud "
        "session instead (start_conformer_search where cloud).",
        help={
            "atoms": "Atom count of the structure, for the time estimates.",
            "model": "oniom only: atoms in the DFT core plus its link atoms, for its estimate "
            "(check_local_core gives the estimate for a real core).",
        },
    ),
    T(
        "list_local_jobs",
        "read",
        "GET",
        "/api/local/jobs",
        "The calculations run on this computer for this investigation (folders in "
        "local-jobs/), newest first: node, method, status (starting, queued behind another "
        "local job, running, cancelling, converged, not_converged, failed, cancelled, or "
        "stopped when the process ended without a result), the optimizer's progress and "
        "whether the result was imported. By default only jobs under way or not yet imported, "
        "without optimizer histories; compact=false for every job in full.",
        defaults={"compact": True},
    ),
    T(
        "get_local_job",
        "read",
        "GET",
        "/api/local/jobs/{job_id}",
        "Where one local job stands, as in list_local_jobs.",
    ),
    T(
        "get_local_job_steps",
        "read",
        "GET",
        "/api/local/jobs/{job_id}/steps",
        "How a local job is going, while it runs or after (D220, what Inspect shows): per "
        "step of the job its type, how it ended, the last energy and the frequencies once "
        "there are any, and every structure written so far with its energy (hartree), scan "
        "point, convergence and the optimizer's criteria, without coordinates. Use it to "
        "see whether an optimization is converging, wandering or stuck before deciding to "
        "wait or cancel; get a structure with get_local_job_step.",
    ),
    T(
        "get_local_job_step",
        "read",
        "GET",
        "/api/local/jobs/{job_id}/steps/{frame}",
        "One structure of a local job so far as XYZ text, with its energy: -1 is the latest. "
        "A running job's structure is not a result: do not save it as a node's geometry "
        "unless the user asks for that.",
        help={
            "frame": "The frame's number in get_local_job_steps, from 0; -1 is the last.",
            "step": "The job's step, as numbered in get_local_job_steps; left out, the "
            "first that has structures.",
        },
    ),
    T(
        "start_local_refine",
        "write",
        "POST",
        "/api/local/jobs",
        "Refine a node's geometry on this computer (D213): a geometry optimization run by the "
        "tools the user installed in Settings (Local calculations), in a process of its own "
        "that goes on when the app is closed. Methods (get_local_tools lists those this "
        "computer offers, with time estimates): gfn2 (GFN2-xTB with tblite, minutes), gxtb "
        "(g-xTB, D216: closer to DFT than GFN2-xTB at a few times its cost, only when the user "
        "installed it), mace-omol (MACE-OMOL-0, D237: a machine-learned potential that keeps "
        "pi-complexes and cycloaddition barriers that xTB loses, seconds a step; only when the "
        "user installed it; for guess structures, its energies are not for comparison with "
        "DFT), b97-3c and r2scan-3c (the whole molecule with Psi4, hours for a 70-atom "
        "complex), oniom (D214: r2SCAN-3c on a core around the "
        "metal or chosen atoms, GFN2-xTB on the rest, H link atoms on the cut bonds; "
        "several times faster than r2scan-3c; check the core with check_local_core first and "
        "pass it as core). With transition true it searches for a transition state (D215) "
        "from a GFN2-xTB Hessian instead of a minimum, and with reacting atoms says whether the "
        "final imaginary mode stays on them (check_local_core gives the atoms of the node's "
        "own imaginary mode as mode_atoms). A gfn2, gxtb or mace-omol TS search starts from a "
        "Hessian at "
        "its own level and ends with frequencies at that level, imported as a frequency "
        "calculation (D217; frequencies true asks for them after a minimum too). With scan "
        "{coordinates: [{kind, atoms, start, end}], points} it runs a relaxed scan instead "
        "(D218): every coordinate goes from start (left out: its value in the structure now) to "
        "end over the same points (concerted), each "
        "point optimized from the one before, imported as a node of its own; with grid true and "
        "two coordinates each given points it runs every pair of their values (D219, gfn2 and "
        "gxtb only). Charge and "
        "multiplicity default to the node's. Optional constraints (atoms from 0) hold atoms "
        "frozen, or distances, angles and dihedrals at their current value or at a target. "
        "The app imports the result onto the node when it finishes. D258: start_geometry_of "
        "(one of get_node_geometries), xyz or build_id starts it from that structure instead of "
        "the node's coordinates (the node's atoms in its order, its charge and multiplicity), "
        "e.g. a structure twisted off a saddle: the job stays the node's, a free species takes a "
        "level it lacks beside its geometry, and otherwise the result goes to a derived node. "
        "It uses the computer's "
        "cores for minutes to hours, so only start one the user asked for, and say the "
        "estimate and ask first when it is over an hour.",
    ),
    T(
        "start_local_ts_guess",
        "write",
        "POST",
        "/api/local/ts-guess",
        "A transition state guess between two structures joined by an edge, on this computer "
        "(D238), with MACE-OMOL-0 (D237; only when the user installed it): both ends optimized, "
        "an IDPP band between them in the start's atom order (D113's match; pairs fixes atoms "
        "by hand, from 1), Sella's saddle search from the band's highest image and a check that "
        "the saddle's imaginary mode is on the bonds that change. Imported by itself as a new "
        "TS node halfway between the ends, no edges, with notes on the band, the bonds and any "
        "warning (two maxima on the band, no single imaginary mode). Both ends need the same "
        "atoms (no species joining on the edge). It is a starting structure for a TS "
        "optimization at the user's own level, not an energy. get_local_tools?atoms=N gives "
        "its time as ts_guess; plan_scan_path shows the match first. Tens of minutes for a "
        "70-atom complex: only start one the user asked for. correct=true (D239, off unless "
        "the user asks) then holds the forming bond at six lengths 0.1 Å apart from the saddle "
        "toward the separated end, minimizes each with MACE and keeps the one with the highest "
        "PBE-D3M(BJ)/def2-SVP single point as a second TS node (its time is ts_guess's "
        "correction_seconds, about half an hour for 70 atoms). D283: for a TS node already "
        "drawn between two minima, give ts_id (find_nodes finds it by name) instead of the "
        "ends: the guess runs between the structures joined to it on its two sides (or "
        "start_id and end_id among them) and is imported onto that TS node, as its geometry "
        "while it has no calculations, else as a derived node of it; when the TS node "
        "numbers its atoms otherwise than the start, it becomes a new node as above. Use its "
        "geometry for the TS node's Saga parent, freezing the bond the step forms or breaks.",
    ),
    T(
        "start_local_scan_path",
        "write",
        "POST",
        "/api/scan-paths/local",
        "A scan path between two structures joined by an edge, on this computer (D297, D318) "
        "by a fixed recipe, with method gfn2 (GFN2-xTB, the default), gxtb (g-xTB) or "
        "mace-omol (MACE-OMOL-0), the last two only when installed (get_local_tools' scan_path "
        "says which are available and why not). From the start's structure, in its atom order "
        "(D113's match, as plan_scan_path shows it; pairs fixes atoms by hand, from 1), it "
        "drives from the start's values to the end's the user's coordinates in drive (D119, at "
        "most four) when given, else the coordinates held at a TS end (held, D114), the bonds "
        "that form or break and the bonds that turn by more than 30° (D118). The recipe: "
        "downhill from a TS end's imaginary mode first, then one concerted relaxed scan and a "
        "staged one (bonds, then dihedrals; drive_order staged runs it first), then the same "
        "from the end back; each try is checked (end reached on the reacting atoms within "
        "0.5 Å, no jump over 0.5 Å, no other bond formed or broken, constrained coordinates "
        "kept) and the first that passes is kept, else the closest as missed with the reasons "
        "in its notes; at most four tries or 60 minutes (A233). constrain (D196) keeps "
        "coordinates fixed in every try; points (default 15) is the constrained optimizations "
        "a stage. Both ends need the same atoms (no species joining on the edge). Imported by "
        "itself as a path node on the edge; MACE energies only locate the top. Its time at "
        "most is get_local_tools?atoms=N's scan_path estimate: only start one the user asked "
        "for.",
    ),
    T(
        "plan_conformer_search",
        "read",
        "GET",
        "/api/conformer-search/plan",
        "What a CREST conformer search of a node would use and where it can run (D318d): per "
        "level (GFN2-xTB, g-xTB) the ALPB solvent of the node's level when xTB knows it, else "
        "gas phase, and whether it runs on this computer and why not; the node's charge and "
        "multiplicity, the default energy window (6 kcal/mol) and, per place (local, cloud), "
        "whether it is available and why not (native Windows has no local CREST: run Chembook "
        "in WSL or use the cloud; the cloud needs Claude Code signed in, the investigation "
        "linked to GitHub and the Claude GitHub App on the repository). Changes nothing; "
        "start_conformer_search starts it.",
    ),
    T(
        "start_conformer_search",
        "write",
        "POST",
        "/api/conformer-search",
        "Start a CREST conformer search of a node's structure, as the app's Conformer search "
        "(CREST)… dialog does (D318d): level gfn2 (GFN2-xTB, with the node's ALPB solvent when "
        "xTB knows it) or gxtb (g-xTB, gas phase), charge and multiplicity from the node, the "
        "energy window (default 6 kcal/mol), and where: local (a local job on this computer, "
        "Linux only) or cloud (a Claude Code cloud session; start false writes the job as a "
        "draft). Minutes to hours: call plan_conformer_search first, show the user the choices "
        "and start only when they agree. Nothing is imported by itself: when a local job "
        "has finished, import_file its `ensemble_path` (from get_local_job) and look at the "
        "preview with the user before commit_import; for a cloud job fetch_cloud_job first.",
    ),
    T(
        "start_local_fix_mode",
        "write",
        "POST",
        "/api/local/fix-mode",
        "Fix an imaginary mode of a minimum on this computer (D261): from the structure of the "
        "node's frequency calculation (calculation_id) at a local level that computes "
        "frequencies (GFN2-xTB, g-xTB or MACE-OMOL-0; not B97-3c, r2SCAN-3c or a Gaussian/ORCA "
        "file), displaced both ways along its lowest imaginary mode by 0.1 Å for the atom "
        "moving most (0.3 Å when neither try loses the imaginary mode), each optimized with "
        "frequencies at the same level; the lower try without an imaginary mode is kept. The "
        "job offers Replace (D260): the user picks in Local jobs whether it replaces the "
        "geometry at that level (and the calculations on it) or goes to a derived node. Only "
        "start one the user asked for; it takes up to four optimizations and frequency jobs.",
    ),
    T(
        "start_local_follow_mode",
        "write",
        "POST",
        "/api/local/follow-mode",
        "Follow a transition state's imaginary mode both ways on this computer (D263c, A184), "
        "to find which minima it links: from its frequency calculation's structure at any "
        "level (a DFT file included; it needs stored normal modes), displaced 0.4 Å along the "
        "lowest imaginary mode on each side (the atom moving most, A188) and each end relaxed "
        "for at most 60 steps with MACE-OMOL-0 (method mace-omol, the default, when installed) "
        "or GFN2-xTB (gfn2). Use it only for a TS that no IRC in the folder and no bond check "
        "along the mode (find_ts_partners) settled: cheapest evidence first. folder "
        "names the folder of outputs whose final structures the ends are also matched "
        "against. The result is never imported: when it has finished, get_follow_mode_ends "
        "matches the ends; an end that matches nothing may become a node with "
        "make_node_from_end. Minutes for 70 atoms with MACE.",
    ),
    T(
        "get_follow_mode_ends",
        "read",
        "GET",
        "/api/local/jobs/{job_id}/ends",
        "The ends of a finished start_local_follow_mode job (D263c, A184): per end (+ and -) "
        "whether it converged and in how many steps, the bonds formed and broken against the "
        "TS, the nodes it matches (the same bonds, weak and metal–hydrogen contacts left out, "
        "and atom-matched RMSD under 0.5 Å, whatever the atom order; nearest first) and the "
        "files of the job's folder it matches; never a TS, a scan or constrained geometry or "
        "a structure with an imaginary frequency (A188); `side` (the side of the mode the end "
        "lies on) and `returned_to_ts` (its distances along the mode still the TS's: it "
        "matches nothing); with `verdict`: links two structures (both ends each match "
        "exactly one: high confidence), one end matches, no end matches, both ends returned to "
        "a TS, or both ends match the same structure (flagged). D267: no match is a mirror "
        "image; an end that matches a node only reflected says `mirror_of` (that minimum is "
        "missing; find_gaps lists it); an end that only resembles the other end's minimum says "
        "`conformer_of` and is a missing conformer: make_node_from_end. A TS left "
        "unsettled is flagged, never guessed. Changes nothing.",
    ),
    T(
        "make_node_from_end",
        "write",
        "POST",
        "/api/local/jobs/{job_id}/ends/{end}/node",
        "Make a node from an end of a mode-follow job that matches nothing (D263c, D319): a "
        "planned minimum labelled '<TS> end +' or 'end −' beside the TS on its canvas, with the "
        "TS's charge and multiplicity, tagged mode-follow. A converged end already carries its "
        "MACE optimization (imported from the job's result, no frequencies; the calculation "
        "list tags it 'Mode-follow end'), so refine it only for a higher level; an end that "
        "did not converge is coordinates only (a partial relaxation is a guess, so no "
        "calculation): start_local_refine on it. Asked again for a node this job made without a "
        "calculation, a converged end's optimization is imported onto it. Refused when the end "
        "matches a node, or has a node's bonds within 1.0 Å (another conformer of it, A193), "
        "naming it, unless anyway is true, and always when the end returned to the TS. Only "
        "when get_follow_mode_ends says the end matches "
        "nothing and the mechanism needs it.",
        help={"end": "+ or - (plus or minus)."},
    ),
    T(
        "start_local_single_points",
        "write",
        "POST",
        "/api/local/single-points",
        "Single points on this computer (D240): the energy of each listed node's structure as "
        "it is, with Psi4, one job per node, run one after another; each is imported onto its "
        "node as a single-point calculation whose geometry level is the node's optimization "
        "(e.g. 'Psi4 PBE-D3M(BJ)/def2-TZVP // MACE MACE-OMOL-0'). With a frequency job at the "
        "geometry level on the node, G at that composite level follows (EN-4). For ranking "
        "conformers or checking guess structures before the user's own HPC runs, not final "
        "energies. Levels (get_local_tools?atoms=N gives single_point_levels with estimates): "
        "pbe-tzvp (the default), pbe-svp, r2scan-3c (lost the barrier of a Ru [2+2] step), "
        "b97-3c and pbe0-tzvp (a hybrid, about twice PBE's time). List a group's members one by "
        "one. Minutes each for a 70-atom complex: only start them when the user asked, and "
        "say the estimate and ask first when the lot is over an hour. D246: geometry_of "
        "{node_id: optimization id} runs a node's single point at another of its optimized "
        "geometries (get_node_geometries), e.g. its MACE geometry beside a DFT one.",
    ),
    T(
        "preview_node_merge",
        "read",
        "POST",
        "/api/nodes/{node_id}/merge-preview",
        "What merging node_id into into_id would do (D262): why it is refused, what it warns "
        "about (real bond changes, geometries at one level further apart than the duplicate "
        "tolerance), the atom match, both nodes' values at each level they share and which "
        "count, `runs` (levels both optimized at: two runs, A194), the geometry the kept "
        "node shows, and the calculations, edges and records that move. Changes nothing; "
        "merge_nodes asks the user to confirm the merge.",
    ),
    T(
        "use_calculation_geometry",
        "write",
        "POST",
        "/api/nodes/{node_id}/geometry-from/{calculation_id}",
        "Make one of the node's calculations the one its geometry comes from (D308): its "
        "final structure becomes the node's geometry, and the node's geometry level and "
        "energies follow it (a different level for G, H and E). Use it only when the automatic "
        "choice is wrong (list_calculations marks the current one with node_geometry; "
        "can_be_node_geometry says which others can be), and say which and why: it changes "
        "which level the node's energies use. Same atoms in the same order only; no derived "
        "node, the change is in the node's history. Pick the earlier one again to go back.",
    ),
    T(
        "get_node_geometries",
        "read",
        "GET",
        "/api/nodes/{node_id}/geometries",
        "The optimized geometries a node holds (D246), its own first, each by the optimization "
        "that ended on it and that optimization's level: a node, and above all a free species, "
        "can keep a geometry at a lower level (MACE, xTB) beside its DFT one, with energies at "
        "each. A pre_optimization one is where the node's own optimization started from.",
    ),
    T(
        "check_local_core",
        "read",
        "POST",
        "/api/local/core",
        "The DFT core of an oniom refine (D214) of a node: suggested from its metal atoms, or "
        "from seed atoms (a reaction's atoms in a metal-free molecule), or checked as given; "
        "with the H link atoms on the bonds it cuts, errors (a cut bond to a metal or a "
        "hydrogen, an electron count that cannot have the multiplicity), warnings and the "
        "time estimate. Atoms are counted from 0. Changes nothing.",
    ),
    T(
        "cancel_local_job",
        "write",
        "POST",
        "/api/local/jobs/{job_id}/cancel",
        "Stop a local job that is waiting or running; nothing is imported from it.",
    ),
    T(
        "import_local_result",
        "write",
        "POST",
        "/api/local/jobs/{job_id}/import",
        "Import a finished local job's result onto the node it was started from. An open page of "
        "the app does this by itself within seconds; use it when a job you started has finished "
        "and is still not imported after a minute (no page is open), or when the user asks. For "
        "a job waiting with a replace_offer (D260), derived true makes a derived node; to "
        "replace, use "
        "replace_with_local_result.",
    ),
    T(
        "import_scan_path",
        "write",
        "POST",
        "/api/jobs/{job_id}/import-path",
        "Import a finished scan path job's outputs/path.xyz (D115) as a new node between its "
        "two ends: no edges, the start's step and branch, its scan playing as a movie. The app "
        "does this by itself while it is open; use it when that failed and the user asks, with "
        "again=true only when the user wants a path whose node was removed imported once more.",
    ),
    T(
        "create_selectivity",
        "write",
        "POST",
        "/api/selectivities",
        "Save a selectivity: two or more named outcomes, each realised by TS nodes or groups "
        "the user names.",
        help={
            "outcomes": "Each {name, members: TS node or group ids, experimental: optional "
            "amount}.",
            "conformers": "'boltzmann' (sum over each outcome's TSs) or 'lowest'.",
            "excess": "'ee', 'de' or 'none' (ratio only).",
            "reference_id": "Optional node or group: each TS is then balanced by the free "
            "species along its route from it, as its node card is. null for none.",
        },
    ),
    T(
        "update_selectivity",
        "write",
        "PATCH",
        "/api/selectivities/{selectivity_id}",
        "Change a saved selectivity; only the fields given change.",
        help={
            "outcomes": "Each {name, members: TS node or group ids, experimental: optional "
            "amount}.",
            "conformers": "'boltzmann' or 'lowest'.",
            "excess": "'ee', 'de' or 'none'.",
            "reference_id": "Optional node or group: each TS is then balanced by the free "
            "species along its route from it, as its node card is. null for none.",
        },
    ),
    T(
        "create_turnover",
        "write",
        "POST",
        "/api/turnovers",
        "Save a turnover (energetic-span TOF) of a closed pathway the user chose.",
        help={
            "path": "Node and group ids; the last returns to an earlier one.",
            "compare_id": "Another turnover to compare with (optional).",
        },
    ),
    T(
        "update_turnover",
        "write",
        "PATCH",
        "/api/turnovers/{turnover_id}",
        "Change a saved turnover; only the fields given change.",
        help={"compare_id": "Another turnover to compare with (optional)."},
    ),
    T(
        "create_conformer_equilibrium",
        "write",
        "POST",
        "/api/equilibria",
        "Save a conformer equilibrium (D171): populations of conformers the user chose and the "
        "rates of the TSs between them.",
        help={
            "members": "Each {id: node or group id, count: equivalent structures it stands "
            "for, 1 unless given}. TS nodes are the barriers; they join the two conformers "
            "they have edges to.",
            "start_id": "The conformer the populations start from over time; null for the "
            "slowest start.",
            "next_ids": "TS nodes or groups of the step that follows, for the Curtin–Hammett "
            "check; each is balanced by the free species from the lowest conformer.",
        },
    ),
    T(
        "update_conformer_equilibrium",
        "write",
        "PATCH",
        "/api/equilibria/{equilibrium_id}",
        "Change a saved conformer equilibrium; only the fields given change.",
        help={
            "members": "Each {id: node or group id, count: equivalent structures it stands "
            "for, 1 unless given}. TS nodes are the barriers; they join the two conformers "
            "they have edges to.",
            "start_id": "The conformer the populations start from over time; null for the "
            "slowest start.",
            "next_ids": "TS nodes or groups of the step that follows, for the Curtin–Hammett "
            "check; each is balanced by the free species from the lowest conformer.",
        },
    ),
    T(
        "create_steric_profile",
        "write",
        "POST",
        "/api/steric-profiles",
        "Save a steric profile (%V_bur settings) and, per node, its atoms.",
        help={
            "radii": "'bondi' or 'crc'.",
            "atoms": "Per node id: {centre, z_axis, xz_plane, excluded} as 1-based atom "
            "lists, or {same_as: node id}, or null to take the node out.",
        },
    ),
    T(
        "update_steric_profile",
        "write",
        "PATCH",
        "/api/steric-profiles/{profile_id}",
        "Change a steric profile; only the fields given change.",
        help={
            "radii": "'bondi' or 'crc'.",
            "atoms": "Per node id: {centre, z_axis, xz_plane, excluded} as 1-based atom "
            "lists, or {same_as: node id}, or null to take the node out.",
        },
    ),
    T(
        "compute_sterics",
        "write",
        "POST",
        "/api/steric-profiles/{profile_id}/compute",
        "Compute %V_bur, quadrants and octants for nodes in a steric profile; results are "
        "saved with the profile.",
        help={"maps": "Also return the steric maps (large grids); usually leave false."},
    ),
    T(
        "create_alignment_set",
        "write",
        "POST",
        "/api/alignment-sets",
        "Save a named alignment set: per node id, 1-based atoms paired in order.",
    ),
    T(
        "update_alignment_set",
        "write",
        "PATCH",
        "/api/alignment-sets/{set_id}",
        "Change an alignment set; a node's list set to null takes it out.",
    ),
]

# D227: the saved energy profiles, the thermochemistry
PROFILE_PATHS_HELP = (
    "Each {ids: node and group ids in order, each joined to the next by a transition "
    "(build them with follow_pathway or get_branch_pathway), branch_id: the branch it was "
    "followed in or null, shown: drawn on the figure (default true), shifts: optional [{at: a "
    "step's index, by: whole columns later}], colour: optional '#rrggbb' or null for the "
    "branch's}."
)
PROFILE_REFERENCE_HELP = (
    "A node or group on one of its pathways that all of them are relative to (D205); null: "
    "the first node shown."
)
TOOLS += [
    T(
        "create_energy_profile",
        "write",
        "POST",
        "/api/energy-profiles",
        "Save a new energy profile (D190): a named figure of pathways the energy drawer opens. "
        "Without a name it is the first free 'Profile N'. Which pathways go in it is the "
        "user's choice of what to compare: never pick a fork by energy. Open it for the user "
        "with set_view (profile_id); save its figure with save_profile_image.",
        help={
            "name": "The profile's name; no two profiles share one.",
            "paths": PROFILE_PATHS_HELP,
            "reference_id": PROFILE_REFERENCE_HELP,
        },
    ),
    T(
        "update_energy_profile",
        "write",
        "PATCH",
        "/api/energy-profiles/{energy_profile_id}",
        "Change a saved energy profile; only the fields given change. `paths` replaces all its "
        "pathways, so read them with list_energy_profiles first and give back the ones that "
        "stay (its `lost` pathways stay whatever is given). The open drawer shows the change "
        "at once.",
        help={
            "name": "The profile's name; no two profiles share one.",
            "paths": PROFILE_PATHS_HELP,
            "reference_id": PROFILE_REFERENCE_HELP,
        },
    ),
    T(
        "duplicate_energy_profile",
        "write",
        "POST",
        "/api/energy-profiles/{energy_profile_id}/duplicate",
        "A copy of a saved energy profile, named '<name> (copy)': change the copy to try "
        "something without touching the user's own.",
    ),
    T(
        "set_thermochemistry",
        "write",
        "PUT",
        "/api/thermochemistry",
        "Change the investigation's thermochemistry (D159): the temperature (K) and the "
        "frequency cutoff (cm⁻¹) of the quasi-harmonic G_qh, and the standard state of G and "
        "G_qh. Every G and G_qh in the investigation, and all that is worked out from them, "
        "changes with it; each value changed is one entry in the history. Only the values "
        "given change; get_energy_options shows the current ones. This is a choice of method: "
        "change it only when the user asked for these values.",
        help={
            "qh_temperature": "Kelvin, above zero.",
            "qh_cutoff": "cm⁻¹, zero or more: frequencies below it are raised to it for the "
            "entropy (Truhlar).",
            "standard_state": "'1 atm' or '1 M'.",
        },
    ),
]

# ---------- deleting: the app asks the user (D91) ----------

CONFIRM_DESCRIPTIONS = {
    "submit_prepared_job": "Ask the user to submit a prepared Gaussian input on the enrolled Saga "
    "or local HPC pilot. The app shows the input, destination and resources for confirmation. "
    "A constrained pre-optimization shows the frozen distance. A TS follow-on shows its "
    "parent and Slurm receipt, selected mode and checkpoint digest. A Saga TS submission also "
    "shows the enrolled checkpoint filename and archived review digest. A Saga node parent "
    "shows the node, its charge and multiplicity, the frozen coordinates, the enrolled job "
    "description and the node request's limits; its TS child also shows the parent's Slurm "
    "job, the selected mode and the checkpoint digest.",
    "saga_exception": "Ask the person to allow one exception to the Saga node-job order "
    "(D303), for one job; never granted while you work on your own. A standing rule the "
    "person set (D306) may approve 'scan_top_running' past a clear top instead, without the "
    "dialog; you cannot set rules, but may suggest one to the person. exception "
    "'scan_top_running': the TS child from the top of a relaxed scan that is still running "
    "(attempt: the scan's attempt ID); the helper snapshots its output, the scan keeps "
    "running (choice 'keep_running'), and the top comes from the snapshot by the same rules "
    "as prepare_saga_scan_top (drops and bonds as there). The dialog shows the rule it sets "
    "aside, your reason and what the job will do. Give the reason: it is recorded with the "
    "job and leads its review and notes. The answer is the prepared TS child for "
    "submit_prepared_job, as prepare_saga_scan_top's. prepare_saga_scan_top with "
    "while_running true asks this same question. For a running scan the dialog offers the "
    "person both ways, keep it running or stop it to salvage (D303d-e); your choice is only a "
    "suggestion and the person picks. exception 'stop_salvage' (attempt: any running node job "
    "of yours; no choice, drops or bonds): the helper snapshots its output, stops it and "
    "snapshots again if it grew; it ends stopped to salvage, is never retried, but its node "
    "goes on (for a scan: prepare_saga_scan_top or prepare_saga_scan_next with snapshot "
    "'latest'). exception 'ts_from_structure' (node_id in place of attempt; D303b): a TS "
    "child from a structure you chose outside the parent and scan path (a node's geometry, "
    "an imported structure, a frame of an output): write it first as a new XYZ with "
    "write_server_file, then pass xyz, xyz_text, source, seed and ts_bonds (1 to 4 bonds); "
    "the helper prepares all steps of the enrolled TS job description from that file, and "
    "the verdict checks the named bonds as frozen ones. It is one of the node request's 2 TS "
    "children; the answer is the prepared TS child for submit_prepared_job.",
    "delete_node": "Delete a node (or free species) with its calculations, notes and every "
    "edge touching it.",
    "delete_group": "Delete a group with its contents: its members, their calculations and "
    "every edge touching any of them.",
    "dissolve_group": "Dissolve a group: the members stay as nodes, edges to the group go.",
    "delete_sub_investigation": "Delete a sub-investigation with everything inside it: its "
    "nodes with their calculations, its groups, the sub-investigations inside it and every edge "
    "touching any of them. To keep the contents, use dissolve_sub_investigation.",
    "dissolve_sub_investigation": "Dissolve a sub-investigation: what it holds goes back onto "
    "the canvas the box is on, where the box was; nothing is deleted.",
    "delete_step": "Delete a reaction step; its nodes stay with no step.",
    "delete_branch": "Delete a branch; its nodes stay with no branch.",
    "delete_transition": "Delete a transition (edge).",
    "remove_coordinates": "Remove the coordinates of a node with no calculations (D90).",
    "undo_import": "Undo the import of one file (D102): give the id of a history entry of type "
    "'calculation' and action 'create' whose `undo` is 'import'. Its calculations, the nodes it "
    "made and the stored copy go, and what it changed on its node is put back. Refused, with "
    "what depends on it, when later work builds on the import.",
    "remove_calculation": "Remove one calculation from its node (D259), with the calculations "
    "stored as sitting on it: removing an optimization also removes the frequency jobs and "
    "single points run at its geometry. The node keeps its other calculations; a copied file "
    "nothing else comes from goes too. When the calculation's import replaced the node's "
    "coordinates and no calculation left is at them, the node gets back the coordinates it had "
    "before (D286; the preview's earlier_coordinates), unless keep_coordinates. Permanent, "
    "like delete_node; to take back a whole imported file, use undo_import.",
    "merge_nodes": "Merge two nodes, or two free species, holding the same molecule (D262): "
    "node_id dissolves into into_id, its calculations (renumbered as into_id when the atoms are "
    "numbered otherwise), edges and records moving onto it. At a level both have, the lower "
    "energy's calculations count and the other's are set aside. Refused for different "
    "molecules, a TS with a minimum, or a mirror image; warned (pass anyway once the user has "
    "seen it) for a real bond change or geometries apart at one level, and refused without "
    "anyway when both hold an optimization at one level (`runs` in the preview: two runs of "
    "one structure, kept as two nodes, A194). See preview_node_merge first; pairs, branch "
    "and anyway are as there. In a playground, while you work on your own, two nodes you "
    "made yourself and nobody changed since merge without asking (D264c).",
    "replace_with_local_result": "Import a finished local job's result onto its node, "
    "replacing the node's geometry at the job's level (D260): the job's replace_offer lists "
    "the optimizations there and the calculations sitting on them, which are removed for good; "
    "when the node's own coordinates came from that level they move to the result.",
    "delete_note": "Delete a note pinned to a node.",
    "delete_selectivity": "Delete a saved selectivity.",
    "delete_turnover": "Delete a saved turnover.",
    "delete_conformer_equilibrium": "Delete a saved conformer equilibrium.",
    "delete_steric_profile": "Delete a steric profile with its results.",
    "delete_energy_profile": "Delete a saved energy profile (the nodes on its pathways stay). "
    "The user is always asked, also for one you made.",
    "delete_alignment_set": "Delete an alignment set.",
}

CONFIRM_NOTE = (
    " The app asks the user in its window and this tool waits for the answer; nothing changes "
    "unless they confirm. If they refuse, do not ask again: ask what they want instead."
)

for _name, _action in ACTIONS.items():
    TOOLS.append(T(_name, "confirm", _action.method, _action.path, CONFIRM_DESCRIPTIONS[_name]))

BY_NAME = {t.name: t for t in TOOLS}
# The tools that change nothing; a client may allow them without asking (the panel, D92).
READ_ONLY_TOOLS = frozenset(t.name for t in TOOLS if t.kind == "read")
# What the Claude panel allows without asking (D92): the read tools, and those whose go-ahead the
# user gives in the app's page (D126).
PANEL_ALLOWED = frozenset(
    t.name for t in TOOLS if (t.kind == "read" and not t.asked) or t.allowed_in_app
)


# ---------- input schemas ----------


def _inline(schema: Any, components: dict[str, Any], seen: frozenset[str] = frozenset()) -> Any:
    """The schema with every $ref to the app's components written out and titles dropped,
    since MCP clients cannot follow references into the app's OpenAPI description."""
    if isinstance(schema, list):
        return [_inline(item, components, seen) for item in schema]
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
        name = ref.rsplit("/", 1)[1]
        if name in seen:
            return {"type": "object"}
        return _inline(components[name], components, seen | {name})
    out = {k: _inline(v, components, seen) for k, v in schema.items() if k != "title"}
    return _not_null(out)


def _not_null(schema: dict[str, Any]) -> dict[str, Any]:
    """An optional field written as anyOf [its type, null] becomes its type alone (D149): some
    clients drop or hide such fields, and a field left out is the same as null here."""
    choices = schema.get("anyOf")
    if not isinstance(choices, list) or len(choices) != 2:
        return schema
    kept = [c for c in choices if c != {"type": "null"}]
    if len(kept) != 1 or not isinstance(kept[0], dict):
        return schema
    rest = {k: v for k, v in schema.items() if k != "anyOf" and not (k == "default" and v is None)}
    return {**kept[0], **rest}


@cache
def openapi() -> dict[str, Any]:
    from chembook3d.app import create_app

    return create_app().openapi()


def _describe(prop: dict[str, Any], name: str, spec: ToolSpec) -> dict[str, Any]:
    text = spec.help.get(name) or FIELD_HELP.get(name)
    if text and "description" not in prop:
        prop = {**prop, "description": text}
    return prop


def input_schema(spec: ToolSpec) -> dict[str, Any]:
    """What the tool takes: the route's path and query parameters and its JSON body's fields,
    side by side."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    if spec.kind == "confirm":
        for name in ACTIONS[spec.name].params:
            properties[name] = _describe({"type": "string"}, name, spec)
            required.append(name)
        if spec.name == "dissolve_group":
            properties["restore_branches"] = {
                "type": "boolean",
                "description": "Members go back to the branches they came from.",
                "default": False,
            }
        if spec.name == "merge_nodes":
            properties["pairs"] = {
                "type": "array",
                "items": {"type": "array", "items": {"type": "integer"}},
                "description": "Atom pairs fixed by hand, 1-based [into_id's atom, node_id's "
                "atom], as in match_atoms.",
                "default": [],
            }
            properties["branch"] = {
                "type": "string",
                "enum": ["none", "keep", "take"],
                "description": "On two different branches: none (shared by both, D67), keep "
                "into_id's, or take node_id's.",
                "default": "none",
            }
            properties["anyway"] = {
                "type": "boolean",
                "description": "Merge despite the preview's warnings.",
                "default": False,
            }
        if spec.name == "remove_calculation":
            properties["keep_coordinates"] = {
                "type": "boolean",
                "description": "Keep the coordinates the calculation's import gave the node "
                "instead of putting back those it had before (D286).",
                "default": False,
            }
        if spec.name == "saga_exception":
            # D303b: ts_from_structure names the node instead of a job
            properties["attempt"] = {
                "type": "string",
                "description": "The job's attempt ID, for scan_top_running and stop_salvage.",
            }
            properties["node_id"] = {
                "type": "string",
                "description": "Only for ts_from_structure: the transition-state node the TS "
                "child is for.",
            }
            required.remove("attempt")
            properties.update(exception_properties())
            required.append("exception")
        properties["reason"] = {
            "type": "string",
            "description": "One sentence for the user on why, shown in the app's dialog.",
        }
        return _closed(properties, required)

    document = openapi()
    components = document.get("components", {}).get("schemas", {})
    operation = document["paths"][spec.path][spec.method.lower()]
    for parameter in operation.get("parameters", []):
        name = parameter["name"]
        properties[name] = _describe(_inline(parameter["schema"], components), name, spec)
        if name in spec.defaults:
            properties[name]["default"] = spec.defaults[name]
        if parameter.get("required"):
            required.append(name)
    content = operation.get("requestBody", {}).get("content", {}).get("application/json")
    if content is not None:
        body = _inline(content["schema"], components)
        for name, prop in body.get("properties", {}).items():
            if name in spec.exclude:
                continue
            if name in properties:
                raise ValueError(f"{spec.name}: body field '{name}' clashes with a parameter")
            properties[name] = _describe(prop, name, spec)
        required += [n for n in body.get("required", []) if n not in spec.exclude]
    return _closed(properties, required)


def _closed(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """A tool's arguments: these and no others (D329)."""
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def unknown_keys(
    schema: dict[str, Any], value: Any, path: str = ""
) -> list[tuple[str, str, list[str]]]:
    """D329: the keys in `value` that `schema` does not list, each as (path of its object, key,
    the keys that object takes). Types and required fields are the app's to check."""
    choices = schema.get("anyOf") or schema.get("oneOf")
    if choices:
        found = [unknown_keys(c, value, path) for c in choices if _fits(c, value)]
        return min(found, key=len, default=[])
    if isinstance(value, list):
        items = schema.get("items")
        if not isinstance(items, dict):
            return []
        return [
            found
            for index, item in enumerate(value)
            for found in unknown_keys(items, item, f"{path}[{index}]")
        ]
    if not isinstance(value, dict):
        return []
    properties = schema.get("properties")
    # An object that lists its fields takes no others unless it says so; one that does not
    # list any takes what it is given.
    others = schema.get("additionalProperties", properties is None)
    out = []
    for key, item in value.items():
        inner = f"{path}.{key}" if path else key
        if properties is not None and key in properties:
            out += unknown_keys(properties[key], item, inner)
        elif isinstance(others, dict):
            out += unknown_keys(others, item, inner)
        elif not others:
            out.append((path, key, list(properties or {})))
    return out


_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def _fits(schema: dict[str, Any], value: Any) -> bool:
    """Whether an anyOf branch is for a value of this JSON type (a list: of these item types)."""
    wanted = _JSON_TYPES.get(schema.get("type", ""))
    if wanted is not None and not isinstance(value, wanted):
        return False
    items = schema.get("items")
    if isinstance(value, list) and isinstance(items, dict):
        return all(_fits(items, item) for item in value)
    return True


def exception_properties() -> dict[str, Any]:
    """D303: what a saga_exception request takes beside the server and attempt, from the
    exception route's own body."""
    spec = BY_NAME["saga_exception"]
    components = openapi().get("components", {}).get("schemas", {})
    operation = openapi()["paths"][spec.path][spec.method.lower()]
    body = _inline(operation["requestBody"]["content"]["application/json"]["schema"], components)
    texts = {
        "exception": "'scan_top_running': the TS child from the top of a scan still running; "
        "'stop_salvage': stop a running node job of yours to use what it has done (D303e); "
        "'ts_from_structure': a TS child of node_id from a structure you chose (D303b).",
        "choice": "Only with 'scan_top_running', a suggestion the person may override: "
        "'keep_running' (the scan goes on, the top from a snapshot) or 'stop' (stopped to "
        "salvage, the top from its salvage snapshot).",
        "drops": "As for prepare_saga_scan_top.",
        "bonds": "As for prepare_saga_scan_top: further bonds of the step checked on the TS "
        "child's imaginary mode (scan_top_running, ts_from_structure).",
        "request_id": "Only for ts_from_structure, as for prepare_saga_node_parent: the node "
        "request to continue; left out, the node's request with room for a TS child.",
        "xyz": "Only for ts_from_structure: file name of the XYZ you wrote in the pilot's "
        "geometries directory with write_server_file, e.g. 'ts-guess.xyz'.",
        "xyz_text": "Only for ts_from_structure: that file's text exactly as you wrote it; the "
        "dialog shows its named bonds, and the helper uses the file only if its SHA-256 matches.",
        "source": "Only for ts_from_structure: where the structure came from, at most 200 "
        "characters (a node's geometry, an imported structure, or a frame of an output, named).",
        "seed": "Only for ts_from_structure, as for prepare_saga_node_parent (D271f).",
        "ts_bonds": "Only for ts_from_structure: 1 to 4 bonds that form or break in the TS, each "
        "[i, j] by atom numbers of the XYZ from 1; recorded as the job's frozen bonds for the "
        "verdict (one imaginary mode meeting the D269 floor on at least one), never "
        "constrained in the input.",
    }
    return {
        name: {**prop, "description": texts[name]} if name in texts else prop
        for name, prop in body.get("properties", {}).items()
    }


def body_fields(spec: ToolSpec) -> set[str] | None:
    """The fields of the route's JSON body, or None when it takes no body."""
    operation = openapi()["paths"][spec.path][spec.method.lower()]
    content = operation.get("requestBody", {}).get("content", {}).get("application/json")
    if content is None:
        return None
    components = openapi().get("components", {}).get("schemas", {})
    return set(_inline(content["schema"], components).get("properties", {})) - set(spec.exclude)


def description(spec: ToolSpec) -> str:
    text = spec.description
    if spec.kind == "confirm":
        text += CONFIRM_NOTE
    return text
