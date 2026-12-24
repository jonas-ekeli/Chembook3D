"""D307, T-IMP-87: steps that only prepare an optimization (an SCF guess, a stability check, a
frequency job at the start geometry) are listed in the preview and not attached to the node as
single points, also when the node holds their geometry (a pre-optimization's end)."""

from chembook3d.api import hpc_jobs
from chembook3d.parsers import gaussian
from chembook3d.services import imports
from tests import gaussian_text as g
from tests.test_import import calculations, commit, node, preview, upload
from tests.test_pre_optimization import DFT_END, PRE_END, labels, pre_optimized_node

TOLERANCE = 0.01
PBE = "#P PBEPBE/6-31G(d) Geom=Check Guess=Read"


def setup_then_optimization(start=PRE_END, end=DFT_END) -> str:
    """Saga's five steps: an HF guess, a PBE single point, a stability check, the optimization
    from the pre-optimization's end, and the frequency job at its result."""
    return g.output(
        g.step("#P HF/STO-3G SP", [start], -74.9),
        g.step(f"{PBE} SP", [start], -76.3),
        g.step(f"{PBE} Stable=(Opt,RRHF)", [start], -76.3),
        g.step(f"{PBE} Opt", [start, end], -76.4, converged=True),
        g.step(f"{PBE} Freq", [end], -76.4, frequencies=[1650.0, 3700.0, 3800.0]),
    )


def assignments(plan: dict) -> list[str]:
    return [s["assignment"] for s in plan["steps"]]


def codes(plan: dict) -> set[str]:
    return {w["code"] for w in plan["warnings"]}


def test_setup_steps_onto_a_pre_optimized_node_are_only_previewed(open_client):
    node_id = pre_optimized_node(open_client)
    plan = upload(open_client, "A_saga.log", setup_then_optimization(), node_id)
    assert [s["type"] for s in plan["steps"]] == [
        "single_point",
        "single_point",
        "other",
        "optimization",
        "frequency",
    ]
    assert assignments(plan) == ["preview"] * 3 + ["node"] * 2
    assert [s["prepares"] for s in plan["steps"]][:3] == [4, 4, 4]
    assert all(s.get("prepares") is None for s in plan["steps"][3:])
    assert {"SETUP", "PRE-OPT"} <= codes(plan)
    setup = next(w for w in plan["warnings"] if w["code"] == "SETUP")
    assert "D307" in setup["message"]
    # Step numbers are listed as numbers: 2 before 10.
    frequencies = g.step(f"{PBE} Freq", [DFT_END], -76.4, frequencies=[1650.0, 3700.0, 3800.0])
    optimization = g.step(f"{PBE} Opt", [PRE_END, DFT_END], -76.4, converged=True)
    setup_step = g.step("#P HF/STO-3G SP", [PRE_END], -74.9)
    ten = g.output(setup_step, optimization, *[frequencies] * 6, setup_step, optimization)
    longer = upload(open_client, "A_ten.log", ten, node_id)
    message = next(w for w in longer["warnings"] if w["code"] == "SETUP")["message"]
    assert "Steps 1, 9 only prepare the optimization in step 2, 10 " in message

    commit(open_client, plan, target_node_id=node_id)
    assert not [c for c in calculations(open_client, node_id) if c["type"] == "single_point"]
    assert [t for t, _ in labels(open_client, node_id)] == [
        "optimization",
        "optimization",
        "frequency",
    ]
    first_atom = node(open_client, node_id)["xyz"].splitlines()[2].split()
    assert float(first_atom[3]) == DFT_END[0][4]


def test_a_separate_single_point_at_the_pre_optimized_geometry_still_attaches(open_client):
    # D246 unchanged: a file with no optimization after it prepares nothing.
    node_id = pre_optimized_node(open_client)
    plan = upload(open_client, "A_sp.log", g.single_point(PRE_END), node_id)
    assert assignments(plan) == ["node"] and "SETUP" not in codes(plan)
    commit(open_client, plan, target_node_id=node_id)
    assert [t for t, _ in labels(open_client, node_id)] == ["optimization", "single_point"]


def test_a_new_node_lists_the_same_steps_without_a_setup_warning(open_client):
    plan = upload(open_client, "A_saga.log", setup_then_optimization())
    assert plan["mode"] == "new"
    assert assignments(plan) == ["preview"] * 3 + ["node"] * 2
    assert "SETUP" not in codes(plan)


def test_a_chosen_step_that_is_a_setup_step_is_not_treated_as_setup(open_client):
    node_id = pre_optimized_node(open_client)
    plan = upload(open_client, "A_saga.log", setup_then_optimization(), node_id)
    chosen = preview(open_client, plan, step=2, target_node_id=node_id)
    assert chosen["chosen_step"] == 2
    assert [s.get("prepares") for s in chosen["steps"]][:3] == [None, None, None]
    assert "SETUP" not in codes(chosen)


def parsed(*texts: str):
    return gaussian.parse(g.output(*texts)).steps


def test_setup_steps_counts_a_frequency_job_before_the_optimization():
    steps = parsed(
        g.step(f"{PBE} Freq", [PRE_END], frequencies=[1650.0, 3700.0, 3800.0]),
        g.step(f"{PBE} Opt", [PRE_END, DFT_END], converged=True),
    )
    assert [s.job_type for s in steps] == ["frequency", "optimization"]
    assert imports.setup_steps(steps, TOLERANCE) == {steps[0].index: steps[1].index}


def test_setup_steps_ignores_a_single_point_after_the_optimization():
    steps = parsed(
        g.step(f"{PBE} Opt", [PRE_END, DFT_END], converged=True),
        g.step(f"{PBE} SP", [DFT_END]),
    )
    assert imports.setup_steps(steps, TOLERANCE) == {}


def test_setup_steps_ignores_a_single_point_elsewhere_than_the_start():
    steps = parsed(
        g.step(f"{PBE} SP", [g.moved(g.WATER, 0.3)]),
        g.step(f"{PBE} Opt", [PRE_END, DFT_END], converged=True),
    )
    assert imports.setup_steps(steps, TOLERANCE) == {}


def test_whole_file_leaves_out_setup_steps_instead_of_refusing_them():
    found = {
        "kind": "steps",
        "steps": [
            {"index": 1, "type": "single_point", "assignment": "preview", "prepares": 4},
            {"index": 2, "type": "frequency", "assignment": "preview", "prepares": 4},
            {"index": 4, "type": "optimization", "assignment": "node"},
        ],
    }
    refused, left_out = hpc_jobs._whole_file(found)
    assert refused == []
    assert [(o["index"], o["type"]) for o in left_out] == [(1, "single_point"), (2, "frequency")]
    assert all("D307" in o["reason"] for o in left_out)


# ---------- D307: notebooks imported before it are repaired once ----------


def test_opening_an_old_notebook_removes_the_setup_steps(open_client, monkeypatch):
    from chembook3d import investigation as inv
    from chembook3d.models import Calculation, HistoryEntry, InvestigationInfo, Node
    from chembook3d.services import repairs

    node_id = pre_optimized_node(open_client)
    # The import as it was before D307: steps 1-3 went onto the node.
    with monkeypatch.context() as patched:
        patched.setattr(imports, "setup_steps", lambda steps, tolerance: {})
        plan = upload(open_client, "A_saga.log", setup_then_optimization(), node_id)
        assert assignments(plan) == ["node"] * 5
        commit(open_client, plan, target_node_id=node_id)
    lone = upload(open_client, "A_sp.log", g.single_point(PRE_END), node_id)
    commit(open_client, lone, target_node_id=node_id)
    investigation = open_client.app.state.investigation
    folder = investigation.folder
    with investigation.sessions.begin() as session:
        geometry_before = session.get(Node, node_id).geometry
        info = session.get(InvestigationInfo, 1)
        info.repairs = [n for n in info.repairs if n != "setup_steps"]
    open_client.post("/api/investigations/close")

    opened = inv.open_investigation(folder)
    try:
        with opened.sessions() as session:
            node_ = session.get(Node, node_id)
            kept = sorted((c.type, c.step_index, c.step_count) for c in node_.calculations)
            # the pre-optimization, the file's optimization and frequency job, the lone SP
            assert kept == [
                ("frequency", 5, 5),
                ("optimization", 1, 1),
                ("optimization", 4, 5),
                ("single_point", 1, 1),
            ]
            assert node_.geometry == geometry_before  # coordinates are never moved
            removed = [
                e
                for e in session.query(HistoryEntry)
                if e.record_id == node_id and e.action == "remove_calculations"
            ]
            assert len(removed) == 1
            assert session.get(InvestigationInfo, 1).repairs == list(repairs.REPAIRS)
            assert session.query(Calculation).count() == 4
    finally:
        opened.close()


def test_the_repair_finishes_a_saga_parent_cut_short_before_d305(open_client, monkeypatch):
    """D307e: a Saga parent imported before D304/D305 kept only its setup steps; its
    constrained optimization (which ended elsewhere) and frequency job were left out."""
    from chembook3d import investigation as inv
    from chembook3d.models import InvestigationInfo, Node, SourceFile

    node_id = pre_optimized_node(open_client)
    held_end = g.moved(PRE_END, 0.2)
    frozen = [" The following ModRedundant input section has been read:", " B 1 2 F", ""]
    text = g.output(
        g.step("#P HF/STO-3G SP", [PRE_END], -74.9),
        g.step(f"{PBE} SP", [PRE_END], -76.3),
        g.step(f"{PBE} Stable=(Opt,RRHF)", [PRE_END], -76.3),
        g.step(f"{PBE} Opt=(Tight,ModRedundant)", [PRE_END, held_end], -76.4, converged=True,
               body=frozen),
        g.step(f"{PBE} Freq", [held_end], -76.4, frequencies=[-425.0, 1600.0, 3600.0]),
    )  # fmt: skip
    with monkeypatch.context() as patched:  # as imported before D305 and D307
        patched.setattr(imports, "setup_steps", lambda steps, tolerance: {})
        plan = upload(open_client, "A_parent.out", text, node_id)
        commit(open_client, plan, target_node_id=node_id, create_derived=False)
    investigation = open_client.app.state.investigation
    folder = investigation.folder
    with investigation.sessions.begin() as session:
        node_ = session.get(Node, node_id)
        assert sorted(c.step_index for c in node_.calculations if c.step_count == 5) == [1, 2, 3]
        geometry_before = node_.geometry
        for source in session.query(SourceFile):
            if source.original_name == "A_parent.out":
                source.origin_path = "saga:/cluster/projects/x/submission/A_parent.out"
        info = session.get(InvestigationInfo, 1)
        info.repairs = [n for n in info.repairs if n != "setup_steps"]
    open_client.post("/api/investigations/close")

    opened = inv.open_investigation(folder)
    try:
        with opened.sessions() as session:
            node_ = session.get(Node, node_id)
            from_file = sorted(
                (c.step_index, c.type, bool(c.constraints))
                for c in node_.calculations
                if c.step_count == 5
            )
            assert from_file == [(4, "optimization", True), (5, "frequency", False)]
            assert node_.geometry == geometry_before  # kept beside, as D305 does
    finally:
        opened.close()
