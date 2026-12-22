"""Levels of theory read as written (D327): T-IMP-89 a solvent given by its dielectric constant,
T-IMP-90 TD-DFT on an excited state's surface, T-IMP-91 older investigations corrected once,
T-IMP-92 the role a frequency job alone suggests (D328). The routes and ORCA keywords of
T-IMP-89 are in test_gaussian_parser.py and test_orca_xtb_parsers.py."""

import shutil

import pytest
from sqlalchemy import select

from chembook3d import investigation as inv
from chembook3d.models import (
    Calculation,
    HistoryEntry,
    InvestigationInfo,
    Selectivity,
)
from chembook3d.parsers import gaussian
from chembook3d.services import levels, repairs
from tests import gaussian_text as g
from tests.test_energies import import_file, level_key, view
from tests.test_import import calculations, node, upload
from tests.test_node_merge import SP_ROUTE, merge, water
from tests.test_orca_xtb_parsers import orca_water
from tests.test_pathway import patch

END = g.moved(g.WATER, 0.01)
SMD = "#P B3LYP/6-31G(d) SCRF=(SMD,Solvent={})"
TD_LEVEL = "Gaussian TD-B3LYP/6-31G(D)"


# ---------- T-IMP-89 ----------


def generic_opt_freq(epsilon: float) -> str:
    """Solvent=Generic: the input gives the dielectric constant, printed with the solvent."""
    line = [g.solvent_line("Generic", epsilon)]
    return g.output(
        g.step(f"{SMD.format('Generic,Read')} Opt", [END], converged=True, body=line),
        g.step("#P B3LYP/6-31G(d) Freq Geom=Check SCRF=Check", [END], frequencies=[1650.0]),
    )


def test_a_generic_solvent_is_named_by_its_dielectric_constant():
    steps = gaussian.parse(generic_opt_freq(7.25)).steps
    assert [s.route.solvent for s in steps] == ["generic, eps=7.25"] * 2
    (unknown,) = gaussian.parse(g.single_point(END, SMD.format("Generic,Read"))).steps
    assert unknown.route.solvent == "generic"


# ---------- T-IMP-90 ----------


@pytest.mark.parametrize(
    ("words", "name", "again", "state"),
    [
        ("TD=(NStates=3,Root=1)", g.TD_TOTAL, True, "TD"),
        ("TD(NStates=5,Root=2)", g.TD_TOTAL, False, "TD(ROOT=2)"),
        ("TDA=(Triplets)", g.TDA_TOTAL, True, "TDA(TRIPLETS)"),
    ],
)
def test_an_excited_optimization_has_that_states_energy(words, name, again, state):
    text = g.td_opt_freq(g.WATER, END, words, name, again=again)
    opt, freq = gaussian.parse(text).steps
    assert opt.geometry_energies == [-76.14, -76.15]
    for step in (opt, freq):
        assert (step.scf_energy, step.energy_label, step.missing) == (-76.15, name, [])
        assert name in step.printed["energy"]
        assert levels.method_of("Gaussian", step.route, 1) == f"{state}-B3LYP"
        assert step.route.method in ("B3LYP", "RB3LYP")  # the functional stays by itself


def test_an_excited_energy_not_printed_is_missing_never_the_scf_energy():
    cut = gaussian.parse(g.td_opt_freq(g.WATER, END, totals=(None, None))).steps[0]
    assert cut.scf_energy is None and cut.geometry_energies == [None, None]
    assert cut.missing == [cut.energy_missing] and "TD-HF/TD-DFT" in cut.missing[0]
    # A double hybrid's (D) correction is not in the total printed.
    text = g.td_opt_freq(g.WATER, END).replace("B3LYP/6-31G(d)", "B2PLYPD3/6-31G(d)")
    for step in gaussian.parse(text).steps:
        assert step.scf_energy is None and "B2PLYPD3" in step.missing[0]
        assert "energy" not in step.printed and step.energy_label is None


def test_excitations_at_one_structure_keep_the_ground_state():
    (step,) = gaussian.parse(g.single_point(END, "#P B3LYP/6-31G(d) TD=(NStates=5)", -76.4)).steps
    assert (step.scf_energy, step.energy_label) == (-76.4, "E(SCF), ground state")
    assert levels.method_of("Gaussian", step.route, 1) == "B3LYP" and step.missing == []


def test_an_excited_state_is_a_level_of_its_own_with_g(open_client):
    node_id = import_file(open_client, "td.log", g.td_opt_freq(g.WATER, END))["node_id"]
    key = level_key(open_client, TD_LEVEL)  # one level for both steps
    values = {t: view(open_client, key, t)["values"][node_id]["value"] for t in ("E", "G", "G_qh")}
    assert values["E"] == -76.15
    assert values["G"] == pytest.approx(-76.15 + 0.0034)
    assert -76.16 < values["G_qh"] < -76.13  # from the same energy
    ranked = {"program": "Gaussian", "method": "TD(ROOT=2)-PM6"}
    assert levels.method_rank(ranked) == levels.SEMI_EMPIRICAL
    assert not levels.needs_basis("Gaussian", "TD-ONIOM(B3LYP/6-31G(D):UFF)")


# ---------- T-IMP-92 (D328), and a single atom ----------


@pytest.mark.parametrize(
    ("frequencies", "role"),
    [
        ([1650.0, 3700.0], "minimum"),
        ([-500.0, 1650.0], "transition_state"),
        ([-500.0, -50.0, 1650.0], "unspecified"),
    ],
)
def test_the_role_a_frequency_job_alone_suggests(open_client, frequencies, role):
    text = g.output(g.step("#P B3LYP/6-31G(d) Freq", [END], frequencies=frequencies))
    assert upload(open_client, "freq.log", text)["suggested"]["role"] == role


ATOM = g.output(
    g.step("#P B3LYP/6-31G(d) Freq", [[("Cl", 17, 0.0, 0.0, 0.0)]], after=g.THERMO.splitlines())
)


def test_an_atom_has_no_frequencies_to_miss():
    assert gaussian.parse(ATOM).steps[0].missing == []


# ---------- T-IMP-91: older investigations ----------


def as_before(session, node_id: str, **fields: str) -> None:
    """The node's calculations as an earlier version stored them: `fields` as it read them, in
    their level (where the file gives those fields) and in a single point's geometry level."""

    def old(level):
        return levels.get_or_create(session, {**levels.fields_of(level), **fields})

    for calculation in session.scalars(select(Calculation).filter_by(node_id=node_id)):
        if all(calculation.parsed_level.get(name) for name in fields):
            calculation.parsed_level = {**calculation.parsed_level, **fields}
            calculation.level = old(calculation.level)
        if calculation.geometry_level is not None:
            calculation.geometry_level = old(calculation.geometry_level)


def opened_again(folder) -> dict:
    """What the investigation holds after it is opened (its repairs run)."""
    opened = inv.open_investigation(folder)
    try:
        with opened.sessions() as session:
            assert sorted(session.get(InvestigationInfo, 1).repairs) == sorted(repairs.REPAIRS)
            return {
                "calculations": {
                    c.id: (
                        levels.label(c.level),
                        levels.label(c.geometry_level),
                        c.result.energy,
                        c.parse_warnings,
                        c.level_id,
                    )
                    for c in session.scalars(select(Calculation))
                },
                "labels": {level.id: levels.label(level) for level in levels.all_levels(session)},
                "saved": {s.name: s.level for s in session.scalars(select(Selectivity))},
                "history": list(
                    session.scalars(
                        select(HistoryEntry.new_value).where(
                            HistoryEntry.source == repairs.SOURCE,
                            HistoryEntry.record_type == "levels",
                        )
                    )
                ),
            }
    finally:
        opened.close()


def not_repaired(folder) -> None:
    opened = inv.open_investigation(folder)
    with opened.sessions.begin() as session:
        info = session.get(InvestigationInfo, 1)
        info.repairs = [r for r in info.repairs if r != "level_names"]
    opened.close()


def test_opening_an_older_notebook_reads_its_levels_again(open_client, tmp_path):
    def solvated(solvent: str) -> str:
        return g.output(
            g.step(f"{SMD.format(solvent)} Opt", [g.WATER, END], converged=True),
            g.step("#P B3LYP/6-31G(d) Freq Geom=Check SCRF=Check", [END], frequencies=[1650.0]),
        )

    made = {
        name: import_file(open_client, f"{name}.log", text)["node_id"]
        for name, text in {
            "dioxane": solvated("1,4-Dioxane"),
            "dce": solvated("1,2-DiChloroEthane"),
            "by hand": solvated("1,4-Dioxane"),
            "generic": generic_opt_freq(7.25),
            "td": g.td_opt_freq(g.WATER, END),
            "td gone": g.td_opt_freq(g.WATER, END, "TD=(Root=2)"),
            "atom": ATOM,
            "orca": orca_water("PBE0", ["%rel method zora end"]),
        }.items()
    }
    single = g.single_point(END, "#P PBE1PBE/def2TZVP SP", -76.5)
    import_file(open_client, "sp.log", single, made["dioxane"])
    (opt, *_rest) = calculations(open_client, made["by hand"])
    patch(open_client, f"/calculations/{opt['id']}", {"solvent": "dioxane"})

    investigation = open_client.app.state.investigation
    folder = investigation.folder
    with investigation.sessions.begin() as session:
        kept = session.get(Calculation, opt["id"]).level
        for name in ("dioxane", "dce", "by hand"):
            as_before(session, made[name], solvent="1")
        session.get(Calculation, opt["id"]).level = kept
        as_before(session, made["generic"], solvent="generic")
        for name in ("td", "td gone"):
            as_before(session, made[name], method="B3LYP")
        as_before(session, made["orca"], method="PBE0")
        for name in ("td", "td gone", "atom"):
            for calculation in session.scalars(select(Calculation).filter_by(node_id=made[name])):
                if name == "atom":
                    calculation.parse_warnings = ["frequencies"]
                    continue
                calculation.result.energy, calculation.result.printed = -76.4, {}
                if name == "td gone":
                    (folder / calculation.source_file.stored_path).unlink(missing_ok=True)
        session.flush()
        used = {c.level_id for c in session.scalars(select(Calculation))}
        used |= {c.geometry_level_id for c in session.scalars(select(Calculation))}
        for level in levels.all_levels(session):
            if level.id not in used:
                session.delete(level)
        ids = {levels.label(level): level.id for level in levels.all_levels(session)}
        cut, generic = (ids[f"Gaussian B3LYP/6-31G(D) SMD({s})"] for s in ("1", "generic"))
        session.add(Selectivity(name="split", level=f"{cut}~{cut}"))
        session.add(Selectivity(name="together", level=f"{generic}~{generic}"))
        nodes = {c.id: (c.node_id, c.type) for c in session.scalars(select(Calculation))}
    open_client.post("/api/investigations/close")
    not_repaired(folder)
    twin = shutil.copytree(folder, tmp_path / "twin")

    found = opened_again(folder)
    after: dict[str, list] = {name: [] for name in made}
    for calculation_id, values in found["calculations"].items():
        name = next(n for n, node_id in made.items() if node_id == nodes[calculation_id][0])
        after[name].append((nodes[calculation_id][1], *values[:4]))
    shown = {name: {(kind, level) for kind, level, *_ in rows} for name, rows in after.items()}
    plain = "Gaussian B3LYP/6-31G(D)"
    dioxane = f"{plain} SMD(1,4-dioxane)"
    # One old level becomes two, and the single point's geometry level follows its optimization.
    assert shown["dioxane"] == {
        ("optimization", dioxane),
        ("frequency", dioxane),
        ("single_point", "Gaussian PBE1PBE/DEF2TZVP"),
    }
    assert {row[2] for row in after["dioxane"]} == {None, dioxane}
    assert {level for _, level in shown["dce"]} == {f"{plain} SMD(1,2-dichloroethane)"}
    assert {level for _, level in shown["generic"]} == {f"{plain} SMD(generic, eps=7.25)"}
    ((_, orca, *_rest),) = after["orca"]  # from the %rel block of its file
    assert orca.startswith("ORCA ZORA-PBE0/DEF2-SVP")
    # Set by hand: kept.
    assert ("optimization", f"{plain} SMD(dioxane)") in shown["by hand"]
    # The excited state's energy, from the file; one whose file is gone keeps all it had.
    assert {(row[1], row[3]) for row in after["td"]} == {(TD_LEVEL, -76.15)}
    assert {(row[1], row[3]) for row in after["td gone"]} == {(plain, -76.4)}
    assert after["atom"][0][4] == []
    # A saved analysis moves when its level's calculations all went one way; the level of
    # another stays for it to name (D251), and nothing else keeps an old level.
    assert found["labels"][found["saved"]["together"].split("~")[0]].endswith("eps=7.25)")
    assert found["saved"]["split"] == f"{cut}~{cut}" and cut in found["labels"]
    assert generic not in found["labels"]
    (entry,) = found["history"]
    assert f"SMD(1) → {dioxane} (3 calculations)" in entry and "2 calculations whose file" in entry

    # A copy repaired on its own (a playground) holds the same levels under the same ids.
    assert opened_again(twin)["calculations"] == found["calculations"]
    # Run again, it changes nothing and writes nothing.
    not_repaired(folder)
    assert opened_again(folder) == found


def test_a_merge_of_nodes_at_a_corrected_level_still_counts_and_undoes(open_client):
    """T-IMP-91: what a merge set aside (D262d) stays aside at the corrected level, and the merge
    can still be undone (D262h). A geometry level without its link follows the optimizations."""

    def solvated(log):
        return log.replace("6-31G(d)", "6-31G(d) SCRF=(SMD,Solvent=1,4-Dioxane)")

    b = water(open_client, "B", energy=-76.4089, sp_energy=-76.45, text=solvated)
    a = water(open_client, "A", energy=-76.4100, sp_energy=-76.44, text=solvated)
    investigation = open_client.app.state.investigation
    with investigation.sessions.begin() as session:
        for node_id in (a, b):
            as_before(session, node_id, solvent="1")
    assert merge(open_client, a, b).status_code == 200

    def values(solvent: str) -> list[float]:
        level = f"Gaussian B3LYP/6-31G(D) SMD({solvent})"
        keys = (level, f"Gaussian B3LYP/DEF2TZVP // {level}")
        shown = (view(open_client, level_key(open_client, key), "G") for key in keys)
        return [found["values"][b]["value"] for found in shown]

    before = values("1")
    with investigation.sessions.begin() as session:
        for calculation in session.scalars(select(Calculation).filter_by(route=SP_ROUTE)):
            calculation.geometry_source = None
    open_client.post("/api/investigations/close")
    not_repaired(investigation.folder)
    open_client.post("/api/investigations/open", json={"folder": str(investigation.folder)})
    assert values("1,4-dioxane") == before
    entry = next(e for e in open_client.get("/api/history").json() if e["action"] == "merge_nodes")
    undone = open_client.post(f"/api/node-merges/{entry['id']}/undo")
    assert undone.status_code == 200, undone.text
    assert node(open_client, a)["label"] == "A"
    assert all(c["set_aside"] == [] for c in calculations(open_client, b))
