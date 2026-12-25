"""D272d–e (T-SSH-46): the app's own check of a finished Saga TS child or minimum."""

import re

import pytest

from chembook3d import saga_records, saga_slip
from chembook3d.api import hpc_jobs
from chembook3d.remote import saga_verify
from tests import gaussian_text as g
from tests import preopt_fixture
from tests.hpc_pilot_runner import linked_minimum_input
from tests.test_saga_node_helper import generated

CHILD_INPUT = "%chk=a\n# Opt\n\nt\n\n0 1\n\n--Link1--\n%chk=a\n# Freq\n\nt\n\n0 1\n\n"
CHILD = {"kind": "child", "input": CHILD_INPUT, "freeze_distance": [1, 2]}
MINIMUM = {"kind": "parent", "input": generated(), "freeze_distance": None}
# Hydrogen 2 leaves the oxygen while hydrogen 3 comes closer, both along their bonds.
SWAP = [(0.0, 0.0, 0.0), (0.38, 0.30, 0.0), (0.38, -0.30, 0.0)]


def sideways(along: float) -> list[tuple[float, float, float]]:
    """D273: hydrogen 2 leaves the oxygen along its bond, while hydrogen 3 moves mostly across
    its bond to the oxygen and only `along` Å towards it, as a migrating atom does."""
    length = (0.76**2 + 0.59**2) ** 0.5
    bond = (-0.76 / length, 0.59 / length)  # oxygen to hydrogen 3
    across = (bond[1], -bond[0])
    third = tuple(0.5 * c - along * b for c, b in zip(across, bond, strict=True))
    return [(0.0, 0.0, 0.0), (0.5 * 0.76 / length, 0.5 * 0.59 / length, 0.0), (*third, 0.0)]


def check(record, text, bonds=None):
    """The verdict; D325: exactly the same one when the output prints both orientations, the
    imaginary mode then read in the standard one it is printed in."""
    verdict = saga_verify.verify(record, text.encode("ascii"), bonds)
    both = saga_verify.verify(record, g.with_standard(text).encode("ascii"), bonds)
    if verdict is not None:
        own = {k: verdict[k] for k in ("output_sha256", "checked")}
        assert {**both, **own} == verdict
    return verdict


def test_a_ts_child_along_the_frozen_bond_is_verified():
    verdict = check(CHILD, preopt_fixture.ts_child_text([1, 2]))
    assert verdict["verified"], verdict["reason"]
    assert verdict["kind"] == "TS" and verdict["imaginary_cm1"] == [-425.0]
    assert [b["atoms"] for b in verdict["bonds"]] == [[1, 2]]
    assert verdict["reason"].startswith("verified TS: converged unconstrained")
    assert len(verdict["output_sha256"]) == 64 and len(verdict["frequency_geometry"]) == 3
    assert saga_verify.note(verdict).startswith("Saga check (D272, ")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"relevant": False}, "does not move atoms 1 and 2 enough"),
        ({"converged": False}, "did not converge"),
        ({"constrained": True}, "was constrained"),
        ({"frequencies": (-425.0, -80.0, 3600.0)}, "2 imaginary frequencies"),
        ({"frequencies": (425.0, 1600.0, 3600.0)}, "0 imaginary frequencies .none."),
    ],
)
def test_a_ts_child_that_is_not_a_ts_is_refused(changes, reason):
    verdict = check(CHILD, preopt_fixture.ts_child_text([1, 2], **changes))
    assert not verdict["verified"]
    assert verdict["reason"].startswith("not a verified TS: ")
    assert re.search(reason, verdict["reason"]), verdict["reason"]


def test_an_unfinished_or_wrong_output_is_refused():
    text = preopt_fixture.ts_child_text([1, 2])
    cut = text[: text.rindex(" Normal termination")]
    assert "not all 2 steps terminated normally" in check(CHILD, cut)["reason"]
    errored = text + " Error termination via Lnk1e\n"
    assert not check(CHILD, errored)["verified"]
    minimum = preopt_fixture.minimum_text()
    assert "not all 2 steps" in check(CHILD, minimum)["reason"]


def test_named_bonds_add_to_the_frozen_one_and_must_change_together():
    text = preopt_fixture.ts_child_text([1, 2], rows=SWAP)
    breaks, forms = {"atoms": [1, 2], "change": "breaks"}, {"atoms": [1, 3], "change": "forms"}
    verdict = check(CHILD, text, [breaks, forms])
    assert verdict["verified"], verdict["reason"]
    assert [(b["atoms"], b["change"]) for b in verdict["bonds"]] == [
        ([1, 2], "breaks"),
        ([1, 3], "forms"),
    ]
    # The mode's sign is arbitrary: the reverse reading is the same TS.
    reverse = [{**breaks, "change": "forms"}, {**forms, "change": "breaks"}]
    assert check(CHILD, text, reverse)["verified"]
    both = check(CHILD, text, [breaks, {**forms, "change": "breaks"}])
    assert not both["verified"] and "do not change together" in both["reason"]
    # A bond named without a change keeps the frozen one checked as well.
    loose = check(CHILD, text, [{"atoms": [3, 2], "change": None}])
    assert [b["atoms"] for b in loose["bonds"]] == [[1, 2], [3, 2]]
    assert not loose["verified"] and "does not move atoms 3 and 2 enough" in loose["reason"]


def test_a_named_bond_outside_the_molecule_is_a_reason_not_a_crash():
    text = preopt_fixture.ts_child_text([1, 2])
    verdict = check(CHILD, text, [{"atoms": [1, 99], "change": None}])
    assert not verdict["verified"] and verdict["unknown_atoms"] == [99]
    assert "names atom 99, but the molecule has 3 atoms" in verdict["reason"]


def test_a_further_bond_with_a_direction_needs_only_to_move_that_way():
    """D273 (Q116a): the frozen bond meets the D269 floor; a further bond named with a change
    only has to change that way, by at least a 0.1 bond share."""
    text = preopt_fixture.ts_child_text([1, 2], rows=sideways(0.15))
    breaks, forms = {"atoms": [1, 2], "change": "breaks"}, {"atoms": [1, 3], "change": "forms"}
    verdict = check(CHILD, text, [breaks, forms])
    assert verdict["verified"], verdict["reason"]
    frozen, further = verdict["bonds"]
    assert frozen["rule"] == "D269" and frozen["eligible"]
    assert further["rule"] == "direction" and not further["eligible"]
    assert further["alignment"] < 0.5 and further["bond_share"] >= saga_verify.DIRECTION_SHARE
    assert "(direction, D273)" in verdict["reason"]
    reverse = [{**breaks, "change": "forms"}, {**forms, "change": "breaks"}]
    assert check(CHILD, text, reverse)["verified"]
    wrong = check(CHILD, text, [breaks, {**forms, "change": "breaks"}])
    assert not wrong["verified"] and "do not change together" in wrong["reason"]
    # Without a second change there is no direction to check: the D269 floor applies.
    alone = check(CHILD, text, [forms])
    assert not alone["verified"] and "does not move atoms 1 and 3 enough" in alone["reason"]
    unnamed = check(CHILD, text, [breaks, {**forms, "change": None}])
    assert not unnamed["verified"] and "D269 needs" in unnamed["reason"]
    # A bond that barely moves cannot show its direction.
    still = check(CHILD, preopt_fixture.ts_child_text([1, 2], rows=sideways(0.03)), [breaks, forms])
    assert not still["verified"]
    assert "too little to tell whether their bond forms" in still["reason"]
    assert "D273 needs 0.1" in still["reason"]


def test_the_frozen_bond_always_meets_the_d269_floor():
    """D273: a direction never stands in for the floor on the bond the parent froze."""
    text = preopt_fixture.ts_child_text([1, 3], rows=sideways(0.15))
    named = [{"atoms": [1, 2], "change": "breaks"}, {"atoms": [1, 3], "change": "forms"}]
    verdict = check({**CHILD, "freeze_distance": [1, 3]}, text, named)
    assert not verdict["verified"]
    assert [b["atoms"] for b in verdict["bonds"]] == [[1, 3], [1, 2]]
    assert "does not move atoms 1 and 3 enough" in verdict["reason"]


def test_a_minimum_has_no_imaginary_frequency():
    verdict = check(MINIMUM, preopt_fixture.minimum_text())
    assert verdict["verified"] and verdict["kind"] == "minimum", verdict["reason"]
    assert verdict["displaced_xyz"] is None


def test_one_imaginary_frequency_gives_the_displaced_geometry():
    verdict = check(MINIMUM, preopt_fixture.minimum_text((-60.0, 1600.0, 3600.0)))
    assert not verdict["verified"]
    assert "one imaginary frequency (-60 cm⁻¹); run one more minimum" in verdict["reason"]
    lines = verdict["displaced_xyz"].splitlines()
    assert lines[0] == "3" and len(lines) == 5
    moved = [
        sum((float(a) - b) ** 2 for a, b in zip(row.split()[1:], frame[1:], strict=True)) ** 0.5
        for row, frame in zip(lines[2:], verdict["frequency_geometry"], strict=True)
    ]
    assert max(moved) == pytest.approx(saga_verify.DISPLACEMENT, abs=1e-6)
    two = check(MINIMUM, preopt_fixture.minimum_text((-60.0, -30.0, 3600.0)))
    assert "2 imaginary frequencies" in two["reason"] and two["displaced_xyz"] is None


# ---------- D342, T-SSH-78: the bonds a minimum changed since its work started ----------
APART = [*g.WATER[:2], ("H", 1, 0.0, -2.0, -1.2)]  # hydrogen 3 far from the oxygen
IMAGINARY = (-60.0, 1600.0, 3600.0)


@pytest.fixture
def request_of(tmp_path):
    """Makes the records of one node request; the first is `a...`, the next `b...`."""
    made = []

    def make(start, *, verdict=None, **fields) -> dict:
        rows = [f"{a[0]} {a[2]} {a[3]} {a[4]}" for a in start]
        record = {"kind": "parent", "request_id": "r", "folder": str(tmp_path), "freeze": None,
                  "input": linked_minimum_input("guess", rows), **fields}  # fmt: skip
        attempt = "abcdef"[len(made)] * 32
        made.append(attempt)
        data = {"prepared": record, "watch": {"job_id": "1"}, "verification": verdict}
        saga_records.put(tmp_path, attempt, data)
        return {**record, "attempt": attempt}

    return make


def ended(record, frequencies=(1600.0, 3600.0, 3700.0)) -> dict:
    """The verdict of a minimum that ended as water, with what follows."""
    text = preopt_fixture.minimum_text(frequencies)
    verdict = saga_verify.verify(record, text.encode("ascii"))
    checked = {k: v for k, v in verdict.items() if k != "reason"}
    saga_slip.say_bonds(record["folder"], record, verdict)
    assert checked.items() <= verdict.items()  # a notice only
    verdict["follow_up"] = hpc_jobs._verdict_follow_up(record["attempt"], record, verdict)
    return verdict


def test_a_minimum_names_the_bonds_it_changed_and_stays_verified(request_of):
    same = ended(request_of(g.WATER))
    assert same["changed_bonds"] == [] and same["reason"].endswith("the same as at the start")
    assert same["follow_up"] == "Prepare its single point with prepare_saga_node_sp (D272f)."

    slipped = ended(request_of(APART))  # the second parent, from its own guess
    assert slipped["verified"]
    [bond] = slipped["changed_bonds"]
    assert (bond["atoms"], bond["bond"], bond["change"]) == ([1, 3], "O1–H3", "formed")
    assert "O1–H3 formed (2.40 → 0.96 Å), so it may be another" in slipped["reason"]
    # both parents are used: the scan is left, and the single point only for a change that is meant
    assert "r: one relaxed scan" in slipped["follow_up"]
    assert "second parent" not in slipped["follow_up"]
    assert slipped["follow_up"].endswith("go on: " + same["follow_up"])
    request_of(APART, kind="scan")
    assert "nothing more: report it" in ended(request_of(APART, retry_of="b" * 32))["follow_up"]


def test_a_minimum_is_compared_with_the_start_of_the_work_behind_it(request_of):
    first = request_of(APART)
    # A retry starts where the first run stopped, already slipped.
    retry = request_of(g.WATER, retry_of=first["attempt"])
    verdict = ended(retry, IMAGINARY)
    assert not verdict["verified"] and len(verdict["changed_bonds"]) == 1
    assert "allows next, with request_id r: the request's second parent" in verdict["follow_up"]
    assert "go on: Write displaced_xyz" in verdict["follow_up"]
    saga_records.change(
        first["folder"], retry["attempt"], lambda data: {**data, "verification": verdict}
    )
    # So does the minimum from the displaced geometry of that retry, but no other second parent.
    rows = [line.split() for line in verdict["displaced_xyz"].splitlines()[2:]]
    again = request_of([(r[0], 0, *map(float, r[1:])) for r in rows])
    assert len(ended(again)["changed_bonds"]) == 1
    assert ended(request_of(g.moved(g.WATER, 0.1)))["changed_bonds"] == []


@pytest.mark.parametrize(
    "fields",
    [
        {"retry_of": "9" * 32},  # a stopped job that is not in this investigation
        {"input": linked_minimum_input("guess", ["8 0 0 0", "1 0 0 1", "1 0 1 0"])},
        {"input": linked_minimum_input("guess", ["O 0 0 0", "H 0 0 1"])},
    ],
)
def test_nothing_is_said_of_bonds_when_the_start_cannot_be_read(request_of, fields):
    record = request_of(g.WATER, **fields)
    verdict = ended(record)
    assert verdict["verified"] and "changed_bonds" not in verdict
    assert "bonds" not in verdict["reason"] and "may be another" not in verdict["follow_up"]


def test_a_guess_gets_no_verdict():
    assert check({**MINIMUM, "freeze_distance": [1, 3]}, preopt_fixture.minimum_text()) is None


# ---------- D302d, T-SSH-57: a TS child of a parent with several frozen coordinates ----------
TWO = {"kind": "child", "input": CHILD_INPUT, "freeze": [[1, 2], [1, 3]]}
SHIFT = [(0.0, 0.0, 0.3), (0.0, 0.0, 0.3), (0.0, 0.0, 0.3)]
SCISSOR = [(0.0, 0.0, 0.0), (-0.18, 0.23, 0.0), (0.18, 0.23, 0.0)]


@pytest.mark.parametrize(("pair", "met"), [([1, 2], [[1, 2]]), ([1, 3], [[1, 3]])])
def test_a_two_bond_child_is_verified_on_either_frozen_bond_and_reports_both(pair, met):
    verdict = check(TWO, preopt_fixture.ts_child_text(pair, rows=preopt_fixture.along(pair)))
    assert verdict["verified"], verdict["reason"]
    assert [(b["atoms"], b["frozen"]) for b in verdict["bonds"]] == [([1, 2], True), ([1, 3], True)]
    assert verdict["met_by"] == met
    assert [b["eligible"] for b in verdict["bonds"]] == [pair == [1, 2], pair == [1, 3]]
    assert "frozen, meets the D269 floor" in verdict["reason"]
    assert "frozen, below it" in verdict["reason"]


def test_a_two_bond_child_moving_neither_bond_is_refused():
    verdict = check(TWO, preopt_fixture.ts_child_text([1, 2], rows=SHIFT))
    assert not verdict["verified"] and len(verdict["bonds"]) == 2 and verdict["met_by"] == []
    assert "moves no frozen bond enough (atoms 1 and 2 alignment" in verdict["reason"]
    assert "on at least one, D302d" in verdict["reason"]


def test_a_concerted_child_checks_its_frozen_bonds_with_their_changes():
    """D302d with D273: one frozen bond meets the floor; another named with a change is
    checked by its direction, and the two change together."""
    named = [{"atoms": [1, 2], "change": "breaks"}, {"atoms": [1, 3], "change": "forms"}]
    swap = check(TWO, preopt_fixture.ts_child_text([1, 2], rows=SWAP), named)
    assert swap["verified"], swap["reason"]
    assert [b["change"] for b in swap["bonds"]] == ["breaks", "forms"]
    text = preopt_fixture.ts_child_text([1, 2], rows=sideways(0.15))
    verdict = check(TWO, text, named)
    assert verdict["verified"], verdict["reason"]
    assert [b["rule"] for b in verdict["bonds"]] == ["D269", "direction"]
    wrong = check(TWO, text, [named[0], {**named[1], "change": "breaks"}])
    assert not wrong["verified"] and "do not change together" in wrong["reason"]
    still = check(TWO, preopt_fixture.ts_child_text([1, 2], rows=sideways(0.03)), named)
    assert not still["verified"] and "too little to tell" in still["reason"]


def test_child_records_before_and_after_d302_name_their_frozen_bonds():
    """A215: a child from before D302 kept its parent's pair in its mode evidence."""
    text = preopt_fixture.ts_child_text([1, 2])
    old = {"kind": "child", "input": CHILD_INPUT, "mode_evidence": {"freeze_distance": [1, 2]}}
    new = {"kind": "child", "input": CHILD_INPUT, "freeze": [[1, 2]],
           "mode_evidence": {"freeze": [[1, 2]]}}  # fmt: skip
    for record in (old, new, CHILD):
        verdict = check(record, text)
        assert verdict["verified"] and [b["atoms"] for b in verdict["bonds"]] == [[1, 2]]
        assert verdict["met_by"] == [[1, 2]]
    assert saga_verify.frozen({"freeze": None, "mode_evidence": {"freeze": [[1, 2]]}}) == []


def test_with_no_frozen_bond_the_child_must_change_a_frozen_angle():
    """D302d: the A202 rule of a scanned angle, on each frozen angle or dihedral."""
    record = {"kind": "child", "input": CHILD_INPUT, "freeze": [[2, 1, 3]]}
    verdict = check(record, preopt_fixture.ts_child_text([1, 2], rows=SCISSOR))
    assert verdict["verified"], verdict["reason"]
    assert verdict["bonds"] == [] and verdict["coordinates"][0]["resolved"]
    assert "the frozen angle of atoms 2, 1 and 3 changes" in verdict["reason"]
    shifted = check(record, preopt_fixture.ts_child_text([1, 2], rows=SHIFT))
    assert not shifted["verified"]
    assert "changes no frozen angle or dihedral above the printed rounding" in shifted["reason"]
    # With a frozen bond, the bond decides; the angle is only reported
    both = {**record, "freeze": [[1, 2], [2, 1, 3]]}
    verdict = check(both, preopt_fixture.ts_child_text([1, 2]))
    assert verdict["verified"] and len(verdict["coordinates"]) == 1


def test_a_parent_with_no_freeze_is_a_minimum_and_one_with_any_a_guess():
    plain = {"kind": "parent", "input": generated(), "freeze": None}
    assert check(plain, preopt_fixture.minimum_text())["kind"] == "minimum"
    angle = {**plain, "freeze": [[2, 1, 3]]}
    assert check(angle, preopt_fixture.minimum_text()) is None


# ---------- D272f, A221, T-SSH-64: the verdict on a single point ----------
SP_INPUT = "%chk=a\n# SP\n\nt\n\n0 1\n\n"
SP = {"kind": "sp", "input": SP_INPUT, "node_label": "TS1", "charge": 0, "multiplicity": 1}
NODE = [[a[0], *a[2:]] for a in g.WATER]
ROUTE = "#P B3LYP/6-31G(d) SP"


def sp_check(text, record=SP, node=NODE):
    return saga_verify.verify(record, text.encode("ascii"), node_geometry=node, tolerance=0.01)


def sp_text(atoms=g.WATER, **options):
    return g.output(g.step(ROUTE, [atoms], **options))


def test_a_good_single_point_is_verified():
    verdict = sp_check(sp_text())
    assert verdict["verified"] and verdict["kind"] == "single point"
    assert verdict["reason"] == "Single point on TS1: verified" and verdict["warnings"] == []
    assert len(verdict["output_sha256"]) == 64


@pytest.mark.parametrize(
    ("text", "record", "reason"),
    [
        (sp_text(terminate=False), SP, "not all 1 steps terminated normally"),
        (
            sp_text(terminate=False, after=(" >>>>>>>>>> Convergence failure -- run terminated.",)),
            SP,
            "SCF did not converge",
        ),
        (sp_text(g.moved(g.WATER, 0.3)), SP, "the geometry is not the node's"),
        (sp_text(charge=1, multiplicity=2), SP, "are not the node's"),
        (sp_text(), {**SP, "charge": -1}, "are not the node's"),
        (sp_text(energy=0.5), SP, "is not finite and negative"),
    ],
)
def test_a_single_point_failing_a_rule_is_unverified_with_its_reason(text, record, reason):
    verdict = sp_check(text, record)
    assert not verdict["verified"]
    assert verdict["reason"].startswith("Single point on TS1: not verified (")
    assert reason in verdict["reason"], verdict["reason"]


def test_spin_contamination_warns_and_the_single_point_stays_verified():
    doublet = {**SP, "multiplicity": 2}
    verdict = sp_check(sp_text(multiplicity=2, spin=(1.2, 0.8)), doublet)
    assert verdict["verified"]
    assert verdict["reason"] == (
        "Single point on TS1: verified (spin contamination <S**2>=1.2, expected 0.75)"
    )
    assert sp_check(sp_text(multiplicity=2, spin=(0.76, 0.75)), doublet)["warnings"] == []
