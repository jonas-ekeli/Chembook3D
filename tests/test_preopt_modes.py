"""Scientific eligibility and copied-output attribution for a synthetic parent job."""

import hashlib
import os

import pytest

from chembook3d import xyz
from chembook3d.remote import saga_prepare
from chembook3d.remote.job_pilot import _freeze_optimization_distance
from chembook3d.remote.preopt_modes import (
    _frequency_evidence,
    inspect_node_parent,
    inspect_preoptimization,
)
from tests.gaussian_text import frequency_block, orientation
from tests.hpc_pilot_runner import linked_minimum_input
from tests.preopt_fixture import WATER, along, write_completed_preopt, write_node_preopt


@pytest.fixture
def parent(tmp_path):
    folder = tmp_path / "submission"
    folder.mkdir()
    minimum = linked_minimum_input("water", ["O 0 0 0", "H 0.76 0.59 0", "H -0.76 0.59 0"])
    (folder / "water.inp").write_text(_freeze_optimization_distance(minimum, [1, 2]), "ascii")
    write_completed_preopt(folder, "water", "123", [1, 2])
    return folder


def inspect(parent):
    return inspect_preoptimization(parent, "water", "123", [1, 2])


def replace(path, old, new, *, last=False):
    # Retain the fixture's known copy-back times to isolate the condition under test.
    timestamp = path.stat().st_mtime_ns
    text = path.read_text("ascii")
    assert old in text
    text = new.join(text.rsplit(old, 1)) if last else text.replace(old, new)
    path.write_text(text, "ascii")
    os.utime(path, ns=(timestamp, timestamp))


def test_mode_requires_motion_along_the_pair(parent):
    evidence = inspect(parent)
    assert (
        evidence["output_sha256"] == hashlib.sha256((parent / "water.out").read_bytes()).hexdigest()
    )
    assert evidence["freeze_distance"] == [1, 2]
    assert evidence["frequency_geometry"] == [[symbol, *coords] for symbol, _, *coords in WATER]
    assert evidence["checkpoint_copy_announced"]
    (mode,) = evidence["modes"]
    assert mode["mode_index"] == 1 and mode["frequency_cm1"] == -425.0
    assert mode["bond_projection"] == pytest.approx(0.96, abs=0.01)
    assert mode["alignment"] > 0.999 and mode["eligible"]
    write_completed_preopt(parent, "water", "123", [1, 2], relevant=False)
    (other,) = inspect(parent)["modes"]
    assert other["frequency_cm1"] == mode["frequency_cm1"]
    assert other["relative_displacement"] > 0
    assert other["alignment"] == other["bond_projection"] == 0.0
    assert not other["eligible"]


def test_another_negative_frequency_retains_its_original_index(parent):
    replace(parent / "water.out", "3600.0000", "-360.0000")
    first, second = inspect(parent)["modes"]
    assert first["eligible"]
    assert (second["mode_index"], second["frequency_cm1"]) == (3, -360.0)
    assert not second["eligible"] and second["relative_displacement"] == 0


def test_completed_parent_with_only_real_frequencies_has_no_candidate(parent):
    replace(parent / "water.out", "-425.0000", "425.0000")
    assert inspect(parent)["modes"] == []


def test_first_rows_of_second_frequency_block_are_mode_numbers():
    # A four-atom molecule has six vibrational modes across two Gaussian blocks.
    coords = [(0, 0, 0), (0, 1, 0), (1, 0, 0), (0, 0, 1)]
    frame = orientation([("O", 8, *point) for point in coords])
    lines = frame + frequency_block([-420, -210, -80, -10, 215, 900], 4) + [""]
    modes = _frequency_evidence(lines, ["O"] * 4, [1, 2], [xyz.Atom("O", *p) for p in coords])[
        "modes"
    ]
    assert [m["mode_index"] for m in modes] == [1, 2, 3, 4]
    assert modes[-1]["frequency_cm1"] == -10


@pytest.mark.parametrize(
    ("mid_y", "point_group", "expected"),
    [
        (0.6, None, 3),  # distinctly bent
        (0.0, None, 4),  # linear with no printed group
        (0.000001, "C1", 4),  # within Cartesian print precision with symmetry disabled
        (0.000001, "C2V", 3),  # Gaussian distinguished a bent structure
        (0.00001, "D*H", 4),  # Gaussian treated the rotor as linear
    ],
)
def test_complete_frequency_spectrum(mid_y, point_group, expected):
    coords = [(-1, 0, 0), (0, mid_y, 0), (1, 0, 0)]
    atoms = [xyz.Atom("O", *p) for p in coords]
    frame = orientation([("O", 8, *p) for p in coords])
    frequencies = [-210.0, 180.0, 230.0, 250.0][:expected]
    complete = frame + frequency_block(frequencies, 3) + [""]
    assert _frequency_evidence(complete, ["O"] * 3, [1, 2], atoms, point_group)["modes"]
    incomplete = frame + frequency_block(frequencies[:-1], 3) + [""]
    with pytest.raises(ValueError, match=f"Expected {expected} vibrational frequencies"):
        _frequency_evidence(incomplete, ["O"] * 3, [1, 2], atoms, point_group)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Starting job 123", "Starting job 124"),
        ("JobName: water", "JobName: old"),
        ("Job exited normally.", "Job was cancelled."),
        (" normally terminated", " abnormal termination"),
        ("Copying './water.out'", "Copying './old.out'"),
        (
            "Job exited normally.",
            "File './water.out' could not be copied back home!\nJob exited normally.",
        ),
    ],
)
def test_inspection_requires_matching_successful_copyback(parent, old, new):
    replace(parent / "water.log", old, new)
    with pytest.raises(ValueError, match="wrapper"):
        inspect(parent)


def test_failed_checkpoint_copy_reports_modes_but_marks_checkpoint_unavailable(parent):
    replace(
        parent / "water.log",
        "Job exited normally.",
        "File './water.fchk.gz' could not be copied back home!\nJob exited normally.",
    )
    assert not inspect(parent)["checkpoint_copy_announced"]


@pytest.mark.parametrize("timestamp", [1, 1795510801])
def test_stale_or_post_wrapper_output_is_not_evidence(parent, timestamp):
    os.utime(parent / "water.out", (timestamp, timestamp))
    with pytest.raises(ValueError, match="modification time"):
        inspect(parent)


@pytest.mark.parametrize(
    ("old", "new", "detail"),
    [
        ("Normal termination of Gaussian", "Error termination of Gaussian", "terminated"),
        ("Stable=(Opt,RRHF)", "SP", "approved project input"),  # D279d: by the route
        ("B3LYP/ChkBasis", "HF/ChkBasis", "approved project input"),
        ("Charge =  0 Multiplicity = 1", "Charge =  0 Multiplicity = 3", "multiplicity"),
        (" Optimization completed.\n    -- Stationary point found.", "", "converge"),
        (" B 1 2 F", " B 1 3 F", "bond"),
        (" Atom  AN", "Missing table", "table|terminated"),
        ("     2   1   0.38", "     1   1   0.38", "order"),
        ("   -0.760000", "   -0.750000", "geometry"),
        (" Frequencies --", " Lost --", "frequencies"),
    ],
)
def test_rejects_incomplete_or_wrong_gaussian_evidence(parent, old, new, detail):
    replace(parent / "water.out", old, new, last=True)
    with pytest.raises(ValueError, match=detail):
        inspect(parent)


def test_another_printed_orientation_supplies_the_displacement_axes(parent):
    path = parent / "water.out"
    text = path.read_text("ascii")
    begin = text.rindex("                          Input orientation:")
    end = text.index(" SCF Done", begin)
    frame = text[begin:end].replace("Input orientation:", "Standard orientation:")
    # Rotate about x. The unchanged imaginary displacements now project only on x.
    frame = frame.replace("0.590000    0.000000", "0.000000    0.590000")
    replace(path, text[begin:end], text[begin:end] + frame, last=True)
    (mode,) = inspect(parent)["modes"]
    assert mode["bond_projection"] == pytest.approx(0.601, abs=0.002)


def test_zero_to_print_precision_is_ineligible(parent):
    path = parent / "water.out"
    replace(path, "-0.38  -0.29", "-0.29   0.38")
    replace(path, " 0.38   0.29", " 0.29  -0.38")
    (mode,) = inspect(parent)["modes"]
    assert 0 < abs(mode["bond_projection"]) < 0.01
    assert not mode["eligible"]


def test_rejects_link_to_other_result(parent, tmp_path):
    output = parent / "water.out"
    try:
        os.link(output, tmp_path / "other.out")
    except PermissionError:
        pytest.skip("This filesystem does not permit hard links.")
    with pytest.raises(ValueError, match="linked"):
        inspect(parent)


def test_pair_motion_mostly_across_the_bond_is_ineligible(parent):
    # D269: the pair's relative motion must lie within 60° of the bond (alignment >= 0.5).
    replace(parent / "water.out", " 0.38   0.29   0.00", " 0.38   0.29   1.80")
    (mode,) = inspect(parent)["modes"]
    assert abs(mode["bond_projection"]) > 0.9 and mode["bond_share"] > 0.25
    assert mode["alignment"] < 0.5 and not mode["eligible"]


@pytest.mark.parametrize(("z", "eligible"), [("4.00", False), ("3.50", True)])
def test_bond_stretch_must_be_a_real_part_of_the_mode(parent, z, eligible):
    # D269: a third atom moving four times further than the bond stretches (a methyl twist,
    # say) leaves the bond a small part of the mode.
    row = "     3   1   0.00   0.00   "
    replace(parent / "water.out", row + "0.00", row + z)
    (mode,) = inspect(parent)["modes"]
    assert mode["alignment"] > 0.999
    assert (mode["bond_share"] >= 0.25) is eligible and mode["eligible"] is eligible


# ---------- D302c, T-SSH-57: a Saga node parent with several frozen coordinates ----------
# Water lies in the xy plane with the oxygen at the origin: a scissor closes the H-O-H angle,
# a shift moves every atom the same way.
SCISSOR = [(0.0, 0.0, 0.0), (-0.18, 0.23, 0.0), (0.18, 0.23, 0.0)]
SHIFT = [(0.0, 0.0, 0.3), (0.0, 0.0, 0.3), (0.0, 0.0, 0.3)]


def _lines(freeze):
    return [saga_prepare.SCAN_LETTERS[len(a)] + " " + " ".join(map(str, a)) + " F" for a in freeze]


def node_parent(tmp_path, freeze, columns, written=None):
    """A Saga node parent's copied-back files and the input the helper wrote for it."""
    folder = tmp_path / "submission"
    folder.mkdir(exist_ok=True)
    minimum = linked_minimum_input("water", ["O 0 0 0", "H 0.76 0.59 0", "H -0.76 0.59 0"])
    submitted = saga_prepare.freeze_coordinates(minimum, _lines(freeze))
    write_node_preopt(folder, "water", "123", _lines(written or freeze), columns)
    return folder, submitted.encode()


def test_a_two_bond_parent_lists_both_bonds_and_is_eligible_on_either(tmp_path):
    freeze = [[1, 2], [1, 3]]
    columns = [(-425.0, along([1, 2])), (-300.0, along([1, 3])), (3600.0, None)]
    folder, submitted = node_parent(tmp_path, freeze, columns)
    evidence = inspect_node_parent(folder, "water", "123", freeze, submitted_input=submitted)
    assert evidence["freeze"] == freeze and evidence["checkpoint_copy_announced"]
    first, second = evidence["modes"]
    for mode in (first, second):
        assert [b["atoms"] for b in mode["bonds"]] == [[1, 2], [1, 3]]
        assert mode["coordinates"] == [] and mode["eligible"]
    assert [b["eligible"] for b in first["bonds"]] == [True, False]
    assert first["met_by"] == [[1, 2]] and first["bonds"][0]["alignment"] > 0.999
    assert [b["eligible"] for b in second["bonds"]] == [False, True]
    assert second["met_by"] == [[1, 3]] and second["frequency_cm1"] == -300.0
    # The single-pair reading of the D266 test jobs refuses a parent with two
    with pytest.raises(ValueError, match="frozen atom pair"):
        inspect_preoptimization(folder, "water", "123", [1, 2], submitted_input=submitted,
                                rule=True)  # fmt: skip


def test_a_mode_moving_no_frozen_bond_is_not_eligible(tmp_path):
    freeze = [[1, 2], [1, 3], [2, 1, 3]]
    columns = [(-425.0, SHIFT), (1600.0, None), (3600.0, None)]
    folder, submitted = node_parent(tmp_path, freeze, columns)
    [mode] = inspect_node_parent(folder, "water", "123", freeze, submitted_input=submitted)["modes"]
    assert not mode["eligible"] and mode["met_by"] == []
    assert not any(b["eligible"] for b in mode["bonds"])
    [angle] = mode["coordinates"]  # reported, though the bonds decide (D302c)
    assert angle["type"] == "angle" and angle["atoms"] == [2, 1, 3] and not angle["resolved"]


def test_with_no_frozen_bond_a_mode_must_change_a_frozen_angle(tmp_path):
    freeze = [[2, 1, 3]]
    for rows, eligible in ((SCISSOR, True), (SHIFT, False)):
        columns = [(-425.0, rows), (1600.0, None), (3600.0, None)]
        folder, submitted = node_parent(tmp_path, freeze, columns)
        [mode] = inspect_node_parent(folder, "water", "123", freeze, submitted_input=submitted)[
            "modes"
        ]
        assert mode["bonds"] == [] and mode["eligible"] is eligible
        [angle] = mode["coordinates"]
        assert angle["resolved"] is eligible and angle["rounding"] > 0
        assert mode["met_by"] == ([[2, 1, 3]] if eligible else [])


def test_the_frozen_lines_must_be_the_records_in_its_order(tmp_path):
    freeze = [[1, 2], [1, 3]]
    columns = [(-425.0, along([1, 2])), (1600.0, None), (3600.0, None)]
    folder, submitted = node_parent(tmp_path, freeze, columns)
    for asked in ([[1, 3], [1, 2]], [[1, 2]], [[1, 2], [1, 3], [2, 1, 3]]):
        with pytest.raises(ValueError, match="Expected the frozen coordinates"):
            inspect_node_parent(folder, "water", "123", asked, submitted_input=submitted)
    # The output froze something else than the submitted input
    folder, submitted = node_parent(tmp_path, freeze, columns, written=[[1, 2]])
    with pytest.raises(ValueError, match="optimized frozen coordinates do not match"):
        inspect_node_parent(folder, "water", "123", freeze, submitted_input=submitted)
    folder, submitted = node_parent(tmp_path, freeze, columns, written=[[2, 1], [3, 1]])
    assert inspect_node_parent(folder, "water", "123", freeze, submitted_input=submitted)["modes"]


def test_the_single_pair_reading_is_unchanged_for_the_d266_jobs(parent):
    """D302g: the local pilot and the operator's test jobs keep `freeze_distance`."""
    evidence = inspect(parent)
    assert evidence["freeze_distance"] == [1, 2] and "freeze" not in evidence
    assert set(evidence["modes"][0]) == {"mode_index", "frequency_cm1", "relative_displacement",
                                         "bond_projection", "alignment", "bond_share",
                                         "resolved", "eligible"}  # fmt: skip
