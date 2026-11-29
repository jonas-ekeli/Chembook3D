"""D272d–e (T-SSH-46): the app's own check of a finished Saga TS child or minimum."""

import re

import pytest

from chembook3d.remote import saga_verify
from tests import preopt_fixture
from tests.test_saga_node_helper import generated

CHILD_INPUT = "%chk=a\n# Opt\n\nt\n\n0 1\n\n--Link1--\n%chk=a\n# Freq\n\nt\n\n0 1\n\n"
CHILD = {"kind": "child", "input": CHILD_INPUT, "freeze_distance": [1, 2]}
MINIMUM = {"kind": "parent", "input": generated(), "freeze_distance": None}
# Hydrogen 2 leaves the oxygen while hydrogen 3 comes closer, both along their bonds.
SWAP = [(0.0, 0.0, 0.0), (0.38, 0.30, 0.0), (0.38, -0.30, 0.0)]


def check(record, text, bonds=None):
    return saga_verify.verify(record, text.encode("ascii"), bonds)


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


def test_guesses_and_single_points_get_no_verdict():
    assert check({**MINIMUM, "freeze_distance": [1, 3]}, preopt_fixture.minimum_text()) is None
    assert check({"kind": "sp", "input": CHILD_INPUT}, preopt_fixture.minimum_text()) is None
