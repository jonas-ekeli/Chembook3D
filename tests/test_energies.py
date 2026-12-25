"""Energies through the API and the thermochemistry module: FR-EN-01…09, FR-GRP-03, EN-1…10.
Test IDs from docs/spec/07 §6 and §3 are named in each test. The oracle for G_qh is Jonas's
script docs/reference/thermochem_corr_G16.py and its .thch outputs (D56–D58)."""

import csv
import functools
import io
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chembook3d import thermochem
from chembook3d.app import create_app
from chembook3d.investigation import LOCK_NAME, OWNER_NAME
from chembook3d.models import Calculation, CalculationResult
from chembook3d.parsers import gaussian
from chembook3d.services import levels, pathways, thermo_model
from chembook3d.units import GAS_CONSTANT, J_PER_MOL_HARTREE
from tests import gaussian_text as g
from tests.test_gaussian_parser import FIXTURES, MINIMUM, TS, TS_SP
from tests.test_import import calculations, commit, fixture, import_ts, named, upload
from tests.test_pathway import (  # noqa: F401
    Example,
    edge,
    example,
    example_template,
    get,
    node,
    open_copy,
    patch,
    post,
)

SCRIPT = Path(__file__).parents[1] / "docs" / "reference" / "thermochem_corr_G16.py"
KCAL = 627.5094740631
TOLERANCE = 0.01 / KCAL  # P29: 0.01 kcal/mol, in hartree
LINEAR_TOLERANCE = 0.001 / KCAL  # D164, D328: 0.001 kcal/mol, in hartree
SVP = {"program": "Gaussian", "method": "B3LYP", "basis": "def2SVP"}
TZVP = {"program": "Gaussian", "method": "B3LYP", "basis": "def2TZVP"}


def thch(name: str) -> float:
    """The script's "Thermic correction" in hartree from its .thch output."""
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return float(re.search(r"Thermic correction = (\S+) H", text).group(1))


def options(client) -> dict[str, list[str]]:
    """Level label → energy types listed in the drop-downs (FR-EN-01)."""
    found = get(client, "/energies/options")
    return {o["label"]: o["types"] for o in found["levels"]}


def level_key(client, label: str) -> str:
    return next(o["key"] for o in get(client, "/energies/options")["levels"] if o["label"] == label)


def view(client, level: str, energy_type: str) -> dict:
    return get(client, f"/energies/view?level={level}&type={energy_type}")


def put(client, path: str, body: dict) -> dict:
    response = client.put(f"/api{path}", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def settings(client, **fields) -> dict:
    response = client.put("/api/settings", json=fields)
    assert response.status_code == 200, response.text
    return response.json()


def import_file(client, name: str, text: str, node_id: str | None = None) -> dict:
    """Import as a new node (a possible duplicate is kept apart), or onto `node_id`."""
    plan = upload(client, name, text, node_id)
    options = named(plan)
    if node_id is None:
        options["duplicate_action"] = "new"
    else:
        options["target_node_id"] = node_id
    return commit(client, plan, **options)


DZ = "Gaussian WB97XD/6-31+G(D) SMD(tetrahydrofuran)"
TZ_DZ = f"Gaussian WB97XD/6-311++G(D,P) SMD(tetrahydrofuran) // {DZ}"
# Real modes below 100 cm⁻¹ in the public samples (tests/fixtures/README.md)
LOW_MODES = {MINIMUM: 18, TS: 17}


# ---------- thermochemistry against the reference script (T-EN-04, T-EN-05) ----------


@pytest.mark.parametrize("name", [MINIMUM, TS])
def test_quasi_harmonic_matches_the_reference_output(open_client, name):
    # T-EN-05 at the defaults (298.15 K, 100 cm⁻¹): the script's .thch "Thermic correction".
    node_id = import_file(open_client, name, fixture(name))["node_id"]
    freq = calculations(open_client, node_id)[-1]
    qh = freq["quasi_harmonic"]
    reference = thch(name.replace(".log", ".thch"))
    assert (qh["temperature"], qh["cutoff"]) == (298.15, 100.0)
    assert qh["raised_modes"] == LOW_MODES[name]
    assert qh["imaginary_excluded"] == (1 if name == TS else 0)
    assert abs(qh["correction"] - reference) < TOLERANCE
    assert qh["correction"] == pytest.approx(reference, abs=1e-12)  # same digits

    g_qh = view(open_client, level_key(open_client, DZ), "G_qh")["values"][node_id]
    assert g_qh["value"] == pytest.approx(freq["result"]["energy"] + reference, abs=1e-9)
    assert g_qh["details"]["temperature"] == 298.15 and g_qh["details"]["cutoff"] == 100.0
    # The job-printed G correction is shown alongside (FR-EN-04).
    assert g_qh["details"]["printed_correction"] == freq["result"]["g_corr"]


@pytest.mark.parametrize(("temperature", "cutoff"), [(350, 50), (298, 150)])
def test_quasi_harmonic_matches_the_script_at_other_settings(
    open_client, tmp_path, temperature, cutoff
):
    # T-EN-05 at non-default T and cutoff: run Jonas's script itself as the oracle.
    source = tmp_path / MINIMUM
    shutil.copyfile(FIXTURES / MINIMUM, source)
    run = subprocess.run(
        [sys.executable, str(SCRIPT), str(source), "-t", str(temperature), "-c", str(cutoff)],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    expected = float(re.search(r"Thermic correction: (\S+) H", run.stdout).group(1))

    settings(open_client, qh_temperature=temperature, qh_cutoff=cutoff)
    node_id = import_file(open_client, MINIMUM, fixture(MINIMUM))["node_id"]
    qh = calculations(open_client, node_id)[-1]["quasi_harmonic"]
    assert (qh["temperature"], qh["cutoff"]) == (temperature, cutoff)
    assert abs(qh["correction"] - expected) < TOLERANCE
    assert qh["correction"] == pytest.approx(expected, abs=1e-12)
    default = thch("aziridinium-phos-full-c1.thch")
    assert abs(qh["correction"] - default) > TOLERANCE  # the settings matter


# A wider grid against the script itself (T-EN-05, D56–D58). Three molecules: a minimum, a TS
# with one imaginary mode, and HCN, a linear molecule. The script stops on a linear molecule
# whose rotational temperatures print as asterisks (D58), but this G09 job prints one
# "Rotational temperature", which the script reads as a linear rotor, the same rotor as D164.
# The script takes whole numbers only for -t and -c. Cutoff 0 raises no mode; 5000 cm⁻¹ is
# above every real mode.
GRID_MOLECULES = [MINIMUM, TS, "HCN_singlet.out"]
GRID_TEMPERATURES = [50, 150, 298, 500, 1000]
GRID_CUTOFFS = [0, 50, 100, 250, 5000]
# The script reads the multiplicity and the rotational symmetry number from the file, not from
# options, so open-shell and symmetric cases are copies of the samples with those two lines
# edited (multiplicity, σ). The script and the app both read the same edited copy.
VARIANTS = [(1, 1), (2, 1), (3, 1), (1, 2), (3, 12)]


def variant_text(name: str, multiplicity: int, symmetry_number: int) -> str:
    text = fixture(name)
    if (multiplicity, symmetry_number) == (1, 1):
        return text
    edited = text.replace(" Multiplicity = 1", f" Multiplicity = {multiplicity}").replace(
        " Rotational symmetry number  1.", f" Rotational symmetry number {symmetry_number:2d}."
    )
    assert edited != text
    return edited


@functools.cache
def variant_step(name: str, multiplicity: int = 1, symmetry_number: int = 1):
    """The parsed frequency step of a sample or its edited copy, parsed once per module."""
    step = gaussian.parse(variant_text(name, multiplicity, symmetry_number)).steps[-1]
    assert (step.multiplicity, step.thermo["symmetry_number"]) == (multiplicity, symmetry_number)
    return step


def app_qh(step, **changes) -> thermochem.QuasiHarmonic:
    t = step.thermo
    given = {
        "frequencies": step.frequencies,
        "scf_energy": step.scf_energy,
        "molecular_mass": t["molecular_mass"],
        "multiplicity": step.multiplicity,
        "rotational_temperatures": t["rotational_temperatures"],
        "symmetry_number": t["symmetry_number"],
        "point_group": t["point_group"],
    }
    return thermochem.quasi_harmonic(**{**given, **changes})


@pytest.fixture(scope="module")
def script_folder(tmp_path_factory) -> Path:
    """One folder for the script's inputs and the .thch files it writes beside them."""
    return tmp_path_factory.mktemp("script")


def run_script(folder: Path, name: str, variant: tuple[int, int], *options: str):
    source = folder / f"m{variant[0]}s{variant[1]}_{name}"
    if not source.exists():  # written once per module, as bytes so the line ends stay LF
        source.write_bytes(variant_text(name, *variant).encode("utf-8"))
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(source), *options],
        capture_output=True,
        text=True,
        cwd=folder,
    )


def script_correction(folder: Path, name: str, variant=(1, 1), *, temperature, cutoff) -> float:
    run = run_script(folder, name, variant, "-t", str(temperature), "-c", str(cutoff))
    assert run.returncode == 0, run.stderr
    return float(re.search(r"Thermic correction: (\S+) H", run.stdout).group(1))


@pytest.mark.parametrize("cutoff", GRID_CUTOFFS)
@pytest.mark.parametrize("temperature", GRID_TEMPERATURES)
@pytest.mark.parametrize("name", GRID_MOLECULES)
def test_quasi_harmonic_matches_the_script_on_a_grid(script_folder, name, temperature, cutoff):
    # T-EN-05 over 3 molecules × 5 temperatures × 5 cutoffs, with the P29 tolerance.
    expected = script_correction(script_folder, name, temperature=temperature, cutoff=cutoff)
    step = variant_step(name)
    qh = app_qh(step, temperature=temperature, cutoff=cutoff)
    assert abs(qh.g_corr - expected) < TOLERANCE
    assert qh.g_corr == pytest.approx(expected, abs=1e-12)  # same digits
    assert qh.imaginary_excluded == (1 if name == TS else 0)
    if cutoff == 0:
        assert qh.raised_modes == 0
    if cutoff == max(GRID_CUTOFFS):
        assert max(step.frequencies) < cutoff and qh.raised_modes == qh.real_modes


@pytest.mark.parametrize("variant", VARIANTS[1:])
@pytest.mark.parametrize("name", GRID_MOLECULES)
def test_quasi_harmonic_matches_the_script_open_shell_and_symmetric(script_folder, name, variant):
    # T-EN-05 for a doublet, a triplet and σ > 1, at two settings each. Against the formula
    # too: only S_elec = R ln(multiplicity) and S_rot's −R ln σ change, so G moves by
    # −RT ln(multiplicity) + RT ln σ from the closed-shell, σ = 1 molecule.
    multiplicity, sigma = variant
    for temperature, cutoff in [(298, 100), (500, 50)]:
        expected = script_correction(
            script_folder, name, variant, temperature=temperature, cutoff=cutoff
        )
        qh = app_qh(variant_step(name, *variant), temperature=temperature, cutoff=cutoff)
        assert abs(qh.g_corr - expected) < TOLERANCE
        assert qh.g_corr == pytest.approx(expected, abs=1e-12)
        closed = app_qh(variant_step(name), temperature=temperature, cutoff=cutoff)
        rt = GAS_CONSTANT * temperature / J_PER_MOL_HARTREE
        shift = -rt * math.log(multiplicity) + rt * math.log(sigma)
        assert qh.g_corr - closed.g_corr == pytest.approx(shift, abs=1e-9)


# ---------- the cases G_qh cannot be computed for ----------


def not_computable(step, **changes) -> thermochem.NotComputable:
    with pytest.raises(thermochem.NotComputable) as caught:
        app_qh(step, **changes)
    return caught.value


@pytest.mark.parametrize(("temperature", "cutoff"), [(0.0, 100.0), (-10.0, 100.0), (298.15, -1.0)])
def test_no_qh_for_a_temperature_at_or_below_zero_or_a_negative_cutoff(temperature, cutoff):
    error = not_computable(variant_step(MINIMUM), temperature=temperature, cutoff=cutoff)
    assert error.code == "W-QH"
    assert error.message == "the temperature must be above zero and the cutoff not negative"


def test_no_qh_for_a_temperature_too_low_as_the_script_refuses(script_folder):
    # At 1 K, hcν/kT of the highest modes overflows exp(); the script stops there too.
    error = not_computable(variant_step(MINIMUM), temperature=1.0)
    assert (error.code, error.message) == ("W-QH", "the temperature is too low to compute G_qh")
    run = run_script(script_folder, MINIMUM, (1, 1), "-t", "1")
    assert run.returncode != 0 and "Temperature may be too low" in run.stderr
    assert app_qh(variant_step(MINIMUM), temperature=10.0).g_corr  # 10 K is still fine


def test_no_qh_without_real_frequencies():
    step = variant_step(TS)
    error = not_computable(step, frequencies=[f for f in step.frequencies if f < 0])
    assert error.code == "W-NOFREQ"
    assert error.message == "the frequency calculation has no real frequencies"


@pytest.mark.parametrize("cutoff", [0.0, 100.0])
def test_no_qh_with_a_frequency_of_zero(cutoff):
    # D325: a printed 0.00 cm⁻¹ was a division by zero; it is neither dropped nor raised.
    step = variant_step(MINIMUM)
    error = not_computable(step, frequencies=[0.0, *step.frequencies[1:]], cutoff=cutoff)
    assert error.code == "W-QH" and "lists 1 frequency of 0 cm⁻¹" in error.message


def test_no_qh_for_an_atom_unless_the_caller_says_it_is_one():
    # The script stops with "No frequencies found". D328: empty frequencies alone never mean an
    # atom (they may not have been read), so this stays W-NOFREQ.
    changes = {
        "frequencies": [],
        "rotational_temperatures": [0.0, 0.0, 0.0],
        "point_group": "KH",
        "molecular_mass": 39.96238,
    }
    assert not_computable(variant_step(MINIMUM), **changes).code == "W-NOFREQ"


# T-EN-66, D328. H and H+: what Gaussian 09 printed (CCL list, 2012-04-12, "energy for proton").
# The others: S°(298.15 K) in J/(mol K) at 1 bar (NIST-JANAF), as G − E at 1 atm.
@pytest.mark.parametrize(
    ("mass", "multiplicity", "g_corr"),
    [
        (1.00783, 2, -0.010654),
        (1.00783, 1, -0.010000),
        (35.453, 1, (6.19737 - 0.29815 * (153.356 - 0.10944)) / 2625.49964),  # Cl-
        (39.948, 1, (6.19737 - 0.29815 * (154.845 - 0.10944)) / 2625.49964),  # Ar
    ],
)
def test_a_single_atom_has_translation_and_electronic_entropy_only(mass, multiplicity, g_corr):
    given = {
        "frequencies": [],
        "scf_energy": -0.5,
        "molecular_mass": mass,
        "multiplicity": multiplicity,
        "rotational_temperatures": None,
        "symmetry_number": None,
        "single_atom": True,
    }
    qh = thermochem.quasi_harmonic(**given)
    assert abs(qh.g_corr - g_corr) < LINEAR_TOLERANCE
    assert abs(qh.h_corr - 0.002360) < LINEAR_TOLERANCE
    assert (qh.zpe, qh.s_vib, qh.s_rot, qh.real_modes) == (0.0, 0.0, 0.0, 0)
    # A bare proton with no SCF energy printed is n/a, never 0.
    for name, said in (
        ("scf_energy", "SCF energy"),
        ("molecular_mass", "molecular mass"),
        ("multiplicity", "multiplicity"),
    ):
        with pytest.raises(thermochem.NotComputable, match=f"from the file: {said}$") as raised:
            thermochem.quasi_harmonic(**{**given, name: None})
        assert raised.value.code == "W-PARSE"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"scf_energy": None}, "values not read from the file: SCF energy"),
        (
            {"molecular_mass": None, "symmetry_number": None},
            "values not read from the file: molecular mass, rotational symmetry number",
        ),
        ({"rotational_temperatures": None}, "values not read from the file: rotational"),
        ({"rotational_temperatures": [1.0, 2.0]}, "three rotational temperatures"),
        ({"point_group": "D*H", "rotational_temperatures": [0.0, 1.0, 2.0]}, "linear"),
    ],
)
def test_no_qh_when_values_are_missing_or_do_not_fit(changes, message):
    error = not_computable(variant_step(MINIMUM), **changes)
    assert error.code == "W-PARSE" and message in error.message


def test_standard_state_correction_needs_a_temperature_above_zero():
    with pytest.raises(ValueError, match="above zero"):
        thermochem.standard_state_correction(0.0)


@pytest.mark.parametrize("name", [MINIMUM, TS])
def test_quasi_harmonic_without_low_modes_equals_the_printed_correction(name):
    # T-EN-04: with no mode below the cutoff (lowest real mode ~14 cm⁻¹, cutoff 10) and the
    # job's T, G_qh equals Gaussian's printed G correction within 0.01 kcal/mol (P29).
    step = gaussian.parse(fixture(name)).steps[-1]
    t = step.thermo
    qh = thermochem.quasi_harmonic(
        frequencies=step.frequencies,
        scf_energy=step.scf_energy,
        molecular_mass=t["molecular_mass"],
        multiplicity=step.multiplicity,
        rotational_temperatures=t["rotational_temperatures"],
        symmetry_number=t["symmetry_number"],
        point_group=t["point_group"],
        temperature=t["temperature"],
        cutoff=10.0,
    )
    assert qh.raised_modes == 0
    assert abs(qh.g_corr - t["g_corr"]) < TOLERANCE
    assert abs(qh.h_corr - t["h_corr"]) < TOLERANCE
    assert abs(qh.zpe - t["zpe"]) < TOLERANCE


LINEAR = "HCN_singlet.out"  # GoodVibes example: G09, B97D/6-31G(d), HCN, C*V, σ = 1


def linear_qh(step, cutoff: float = 0.0, **changes) -> thermochem.QuasiHarmonic:
    t = step.thermo
    given = {
        "frequencies": step.frequencies,
        "scf_energy": step.scf_energy,
        "molecular_mass": t["molecular_mass"],
        "multiplicity": step.multiplicity,
        "rotational_temperatures": t["rotational_temperatures"],
        "symmetry_number": t["symmetry_number"],
        "point_group": t["point_group"],
        "temperature": t["temperature"],
        "cutoff": cutoff,
    }
    return thermochem.quasi_harmonic(**{**given, **changes})


def test_linear_molecule_reproduces_gaussian_thermochemistry():
    # T-EN-43, D164 (extends D58): a real Gaussian job on a linear molecule (HCN, C*V, σ = 1,
    # 3N − 5 = 4 modes, one rotational temperature). With cutoff 0 the linear rigid rotor
    # gives Gaussian's printed G, H and ZPE corrections within 0.001 kcal/mol.
    step = gaussian.parse(fixture(LINEAR)).steps[-1]
    t = step.thermo
    assert (t["point_group"], t["symmetry_number"]) == ("C*V", 1)
    assert t["rotational_temperatures"] == [2.08853]
    assert len(step.frequencies) == 4
    qh = linear_qh(step)
    assert qh.linear and qh.real_modes == 4 and qh.raised_modes == 0
    assert abs(qh.g_corr - t["g_corr"]) < LINEAR_TOLERANCE
    assert abs(qh.h_corr - t["h_corr"]) < LINEAR_TOLERANCE
    assert abs(qh.zpe - t["zpe"]) < LINEAR_TOLERANCE
    # Gaussian's table: S rotational 11.846 cal/mol-K (two rotations, not three).
    assert qh.s_rot * KCAL * 1000 == pytest.approx(11.846, abs=0.001)
    # Truhlar's raise still applies to the vibrational entropy only (D56).
    raised = linear_qh(step, cutoff=800.0)
    assert raised.raised_modes == 2 and raised.zpe == qh.zpe and raised.s_vib < qh.s_vib
    # The independent RRHO formulas behind the synthetic CO2 job print Gaussian's numbers too.
    printed = g.rrho_linear(
        step.frequencies, t["molecular_mass"], t["rotational_temperatures"][0], 1
    )
    for key in ("zpe", "h_corr", "g_corr"):
        assert abs(printed[key] - t[key]) < LINEAR_TOLERANCE


@pytest.mark.parametrize(("point_group", "sigma"), [("D*H", 2), ("C*V", 1)])
def test_linear_symmetry_number_and_point_group(point_group, sigma):
    # T-EN-44, D164: CO2 (D*H, σ = 2) and the same numbers as an unsymmetric linear molecule
    # (C*V, σ = 1, as CO or HCl): the symmetry number is read from the file and counts as
    # R ln σ in S_rot; G_qh at cutoff 0 equals the printed G correction within 0.001 kcal/mol.
    step = gaussian.parse(g.co2_freq(point_group, sigma)).steps[-1]
    t = step.thermo
    assert (t["point_group"], t["symmetry_number"]) == (point_group, sigma)
    assert t["rotational_temperatures"] == [g.CO2_ROTATIONAL_TEMPERATURE]
    qh = linear_qh(step)
    assert qh.linear and qh.real_modes == 4
    assert abs(qh.g_corr - t["g_corr"]) < LINEAR_TOLERANCE
    assert abs(qh.h_corr - t["h_corr"]) < LINEAR_TOLERANCE
    one = linear_qh(step, symmetry_number=1)
    gas_constant = 8.314462618 / 2625499.639  # hartree/K per molecule-mole
    assert one.s_rot - qh.s_rot == pytest.approx(gas_constant * math.log(sigma), rel=1e-6)


def test_linear_molecule_has_a_quasi_harmonic_value(open_client):
    # T-EN-10 as changed by D164: a linear molecule gets G_qh, listed and valued like any
    # other; HCN's lowest mode (739 cm⁻¹) is above the default cutoff, so G_qh equals G.
    node_id = import_file(open_client, LINEAR, fixture(LINEAR))["node_id"]
    freq = calculations(open_client, node_id)[-1]
    qh = freq["quasi_harmonic"]
    assert qh["code"] is None and qh["correction"] is not None
    assert abs(qh["correction"] - freq["result"]["g_corr"]) < LINEAR_TOLERANCE

    label = next(label for label in options(open_client) if "B97D" in label)
    assert "G_qh" in options(open_client)[label]
    key = level_key(open_client, label)
    value = view(open_client, key, "G_qh")["values"][node_id]
    printed = view(open_client, key, "G")["values"][node_id]
    assert value["value"] is not None and value.get("code") is None
    assert abs(value["value"] - printed["value"]) < LINEAR_TOLERANCE


CHLORIDE = ("Cl", 17, 3.0, 0.0, 0.0)
# As Gaussian prints a single atom's: no rotational temperatures, no vibrations.
CHLORIDE_THERMO = """ Temperature   298.150 Kelvin.  Pressure   1.00000 Atm.
 Molecular mass:    34.96885 amu.
 Rotational symmetry number  1.
 Zero-point correction=                           0.000000 (Hartree/Particle)
 Thermal correction to Energy=                    0.001416
 Thermal correction to Enthalpy=                  0.002360
 Thermal correction to Gibbs Free Energy=        -0.015023
 Sum of electronic and thermal Free Energies=        -460.265023"""


def test_an_atom_balances_a_quasi_harmonic_profile(open_client):
    # T-EN-66, D328: chloride as a free species has G_qh, equal to its printed G; it was
    # W-NOFREQ, which left every G_qh profile it balances n/a.
    route = "#P B3LYP/6-31G(d) Freq"
    chloride = g.output(
        g.step(route, [[CHLORIDE]], -460.25, charge=-1, after=CHLORIDE_THERMO.splitlines())
    )
    ion = import_file(open_client, "cl.out", chloride)["node_id"]
    modes = [1650.0, 3700.0, 3800.0]
    # D163: the water's Scale=0.97 is behind its H and G; an atom has no frequency to scale.
    water = import_file(
        open_client, "a.out", g.output(g.step(f"{route} Scale=0.97", [g.WATER], frequencies=modes))
    )["node_id"]
    adduct = import_file(
        open_client,
        "b.out",
        g.output(
            g.step(
                f"{route} Scale=0.97", [[*g.WATER, CHLORIDE]], -536.67, charge=-1, frequencies=modes
            )
        ),
    )["node_id"]
    key = level_key(open_client, "Gaussian B3LYP/6-31G(D)")

    def value(node_id, energy_type="G_qh"):
        return view(open_client, key, energy_type)["values"][node_id]

    printed = value(ion, "G")
    assert printed["value"] == pytest.approx(-460.265023, abs=1e-9) and printed["check"] is None
    found = value(ion)
    assert abs(found["value"] - printed["value"]) < LINEAR_TOLERANCE
    assert found["code"] is None and found["check"] is None and not value(water, "G")["check"]
    qh = calculations(open_client, ion)[-1]["quasi_harmonic"]
    assert (qh["code"], qh["raised_modes"], qh["imaginary_excluded"]) == (None, 0, 0)

    # An atom's job is found by its mass where no G was read; a molecule's without either is not.
    given = CalculationResult(frequencies=[], molecular_mass=34.96885)
    for rows, there in (([["Cl", 0.0, 0.0, 0.0]], True), ([["Cl", 0.0, 0.0, 0.0]] * 2, False)):
        calculation = Calculation(geometry=rows, result=given)
        assert thermo_model.has_thermochemistry(calculation) is there

    put(open_client, f"/nodes/{ion}/kind", {"kind": "species"})
    joined = edge(open_client, water, adduct)["id"]
    body = {"species_id": ion, "direction": "joins", "count": 1}
    put(open_client, f"/transitions/{joined}/species", body)
    body = {"paths": [[water, adduct]], "reference_id": water, "level": key, "type": "G_qh"}
    points = post(open_client, "/energies/profile", body, status=200)["profiles"][0]["points"]
    expected = value(adduct)["value"] - value(water)["value"] - found["value"]
    assert points[1]["relative"] == pytest.approx(expected, abs=1e-9)

    # D95, D160: 1 M, another temperature and the species' own concentration.
    r = GAS_CONSTANT / J_PER_MOL_HARTREE
    settings(open_client, standard_state="1 M")
    assert (value(ion)["value"] - found["value"]) * KCAL == pytest.approx(1.894, abs=1e-3)
    settings(open_client, standard_state="1 atm", qh_temperature=350.0)
    warm = -460.25 + 350.0 * (2.5 * r - (36.586 / 1000 / KCAL + 2.5 * r * math.log(350 / 298.15)))
    assert abs(value(ion)["value"] - warm) < LINEAR_TOLERANCE  # S(298.15 K) 36.586 cal/mol-K
    patch(open_client, f"/nodes/{ion}", {"concentration": {"kind": "molar", "molarity": 0.1}})
    settings(open_client, qh_temperature=298.15)
    shift = 1.8943 + 298.15 * r * KCAL * math.log(0.1)
    assert (value(ion)["value"] - found["value"]) * KCAL == pytest.approx(shift, abs=1e-3)


def test_inconsistent_rotational_data_is_a_parse_warning():
    # T-EN-45, D164: rotational temperatures that describe neither rotor give W-PARSE, never
    # a wrong value; W-LINEAR is no longer raised.
    common = {
        "frequencies": [640.5, 640.5, 1372.5, 2436.0],
        "scf_energy": -188.58,
        "molecular_mass": 43.99,
        "multiplicity": 1,
        "symmetry_number": 2,
    }
    for rotational, group in (([0.56, 0.9], "D*H"), ([0.56, 0.9], None), ([0.0], "C*V")):
        with pytest.raises(thermochem.NotComputable) as raised:
            thermochem.quasi_harmonic(
                **common, rotational_temperatures=rotational, point_group=group
            )
        assert raised.value.code == "W-PARSE"
    # A list with the zero about the axis and two equal values is a linear rotor.
    zero_first = thermochem.quasi_harmonic(
        **common, rotational_temperatures=[0.0, 0.5613, 0.5613], point_group="D*H"
    )
    single = thermochem.quasi_harmonic(
        **common, rotational_temperatures=[0.5613], point_group="D*H"
    )
    assert zero_first == single and single.linear


def test_two_frequency_jobs_in_one_file_use_only_the_selected_step(open_client):
    # T-EN-11: the script would collect the modes of both steps; the app uses one step.
    first = g.step("#P B3LYP/6-31G(d) Freq", [g.WATER], frequencies=[50.0, 1650.0, 3700.0])
    second = g.step("#P B3LYP/6-31G(d) Freq", [g.WATER], frequencies=[80.0, 1600.0, 3750.0])
    node_id = import_file(open_client, "two-freq.out", g.output(first, second))["node_id"]
    freqs = [c for c in calculations(open_client, node_id) if c["type"] == "frequency"]
    assert len(freqs) == 2

    def qh(frequencies):
        return thermochem.quasi_harmonic(
            frequencies=frequencies,
            scf_energy=-76.4089,
            molecular_mass=18.01056,
            multiplicity=1,
            rotational_temperatures=[40.05, 20.12, 13.39],
            symmetry_number=2,
        ).g_corr

    assert freqs[0]["quasi_harmonic"]["correction"] == pytest.approx(qh([50.0, 1650.0, 3700.0]))
    assert freqs[1]["quasi_harmonic"]["correction"] == pytest.approx(qh([80.0, 1600.0, 3750.0]))
    both = qh([50.0, 1650.0, 3700.0, 80.0, 1600.0, 3750.0])
    value = view(open_client, level_key(open_client, "Gaussian B3LYP/6-31G(D)"), "G_qh")
    chosen = value["values"][node_id]
    # The latest frequency step at the geometry level is the thermal-correction source.
    assert chosen["thermo_calculation_id"] == freqs[1]["id"]
    assert chosen["value"] == pytest.approx(-76.4089 + qh([80.0, 1600.0, 3750.0]))
    assert chosen["value"] != pytest.approx(-76.4089 + both)


# ---------- composite levels (T-EN-01, 02, 03, 07, 09) ----------


def test_composite_free_energy_and_mixed_levels(open_client):
    ts_id = import_ts(open_client)
    import_file(open_client, TS_SP, fixture(TS_SP), ts_id)
    min_id = import_file(open_client, MINIMUM, fixture(MINIMUM))["node_id"]
    edge_id = edge(open_client, min_id, ts_id)["id"]

    # T-EN-07: only combinations with values are listed.
    assert options(open_client) == {DZ: ["E", "H", "G", "G_qh"], TZ_DZ: ["E", "H", "G", "G_qh"]}

    # T-EN-02: G(TZ//DZ) = E(SP, TZ) + (G − E) from the DZ frequency job (EN-4).
    sp = next(c for c in calculations(open_client, ts_id) if c["type"] == "single_point")
    freq = next(c for c in calculations(open_client, ts_id) if c["type"] == "frequency")
    tz = view(open_client, level_key(open_client, TZ_DZ), "G")
    assert sp["result"]["energy"] == -2091.36217372
    value = tz["values"][ts_id]
    assert value["value"] == pytest.approx(-2091.36217372 + freq["result"]["g_corr"], abs=1e-9)
    assert (value["energy_calculation_id"], value["thermo_calculation_id"]) == (
        sp["id"],
        freq["id"],
    )

    # T-EN-01: the minimum has no TZ single point, so the edge shows n/a; no fallback to DZ
    # (EN-3).
    assert tz["values"][min_id]["value"] is None
    assert tz["edges"][edge_id]["delta"] is None
    dz = view(open_client, level_key(open_client, DZ), "G")
    min_freq = calculations(open_client, min_id)[-1]
    # With printed G at one level, ΔG is the difference of the job-printed free energies.
    printed = freq["result"]["g"] - min_freq["result"]["g"]
    assert dz["edges"][edge_id]["delta"] == pytest.approx(printed, abs=2e-6)


def test_free_energy_needs_a_frequency_calculation_at_the_geometry_level(open_client):
    # T-EN-03, FR-EN-03: with E selected the node has a value; with G it is n/a + W-NOFREQ.
    opt_only = g.output(g.step("#P B3LYP/6-31G(d) Opt", [g.WATER], converged=True))
    node_id = import_file(open_client, "opt.out", opt_only)["node_id"]
    key = level_key(open_client, "Gaussian B3LYP/6-31G(D)")
    assert options(open_client) == {"Gaussian B3LYP/6-31G(D)": ["E"]}  # T-EN-07
    assert view(open_client, key, "E")["values"][node_id]["value"] == -76.4089
    missing = view(open_client, key, "G")["values"][node_id]
    assert missing["value"] is None and missing["code"] == "W-NOFREQ"


def test_frequency_at_another_level_is_not_used_for_free_energy(open_client):
    # T-EN-09: a later freq at def2TZVP on a 6-31G(d) geometry. G at the geometry level uses
    # only the 6-31G(d) freq, and the TZVP freq's own energy is at TZVP // 6-31G(d).
    node_id = import_file(open_client, "opt-freq.out", g.opt_freq(g.WATER, g.WATER))["node_id"]
    other = g.output(
        g.step("#P B3LYP/def2TZVP Freq", [g.WATER], -76.46, frequencies=[1600.0, 3600.0, 3700.0])
    ).replace("0.003400", "0.009900")
    plan = upload(open_client, "tzvp-freq.out", other, node_id)
    assert any("geometry level" in w["message"] for w in plan["warnings"])  # FR-IMP-13 flag
    commit(open_client, plan, target_node_id=node_id)
    tzvp_freq = next(
        c for c in calculations(open_client, node_id) if c["result"]["g_corr"] == 0.0099
    )

    listed = options(open_client)
    composite = "Gaussian B3LYP/DEF2TZVP // Gaussian B3LYP/6-31G(D)"
    assert listed == {
        "Gaussian B3LYP/6-31G(D)": ["E", "H", "G", "G_qh"],
        composite: ["E", "H", "G", "G_qh"],
    }
    at_geometry = view(open_client, level_key(open_client, "Gaussian B3LYP/6-31G(D)"), "G")
    assert at_geometry["values"][node_id]["value"] == pytest.approx(-76.4089 + 0.0034)
    at_tzvp = view(open_client, level_key(open_client, composite), "G")["values"][node_id]
    assert at_tzvp["value"] == pytest.approx(-76.46 + 0.0034)
    assert at_tzvp["thermo_calculation_id"] != tzvp_freq["id"]
    # D250: E names the frequency job its check used too, the one at the geometry level, not
    # the node's latest (the TZVP one), so the node panel shows that job's imaginary count.
    own_freq = next(
        c
        for c in calculations(open_client, node_id)
        if c["type"] == "frequency" and c["id"] != tzvp_freq["id"]
    )
    for key in ("Gaussian B3LYP/6-31G(D)", composite):
        for energy_type in ("E", "G"):
            value = view(open_client, level_key(open_client, key), energy_type)["values"][node_id]
            assert value["check_calculation_id"] == own_freq["id"], (key, energy_type)


def test_energies_come_only_from_calculation_results(open_client):
    # FR-EN-08, EN-1: there is no way to type an energy; unknown fields are not stored.
    node_id = import_file(open_client, "opt-freq.out", g.opt_freq(g.WATER, g.WATER))["node_id"]
    calc = calculations(open_client, node_id)[0]
    open_client.patch(f"/api/calculations/{calc['id']}", json={"energy": 1.0, "g": 2.0})
    open_client.patch(f"/api/nodes/{node_id}", json={"energy": 1.0})
    key = level_key(open_client, "Gaussian B3LYP/6-31G(D)")
    assert view(open_client, key, "E")["values"][node_id]["value"] == -76.4089


def test_unit_switch_changes_display_not_stored_values(open_client):
    # T-EN-06, FR-EN-07: the table's ΔX follows the unit; stored hartree values do not change.
    a = import_file(open_client, "a.out", g.opt_freq(g.WATER, g.WATER, -76.40))["node_id"]
    moved = g.moved(g.WATER, 0.2)
    b = import_file(open_client, "b.out", g.opt_freq(moved, moved, -76.39))["node_id"]
    edge(open_client, a, b)
    key = level_key(open_client, "Gaussian B3LYP/6-31G(D)")
    body = {"paths": [[a, b]], "level": key, "type": "E"}
    shown = {}
    for unit in ("kcal/mol", "kJ/mol", "eV", "hartree"):
        settings(open_client, energy_unit=unit)
        shown[unit] = post(open_client, "/energies/table", body, status=200)["rows"][1][-2]
        assert view(open_client, key, "E")["values"][b]["value"] == -76.39
    assert shown == {"kcal/mol": "6.28", "kJ/mol": "26.25", "eV": "0.272", "hartree": "0.010000"}


def test_quasi_harmonic_settings_are_checked(open_client):
    assert open_client.put("/api/settings", json={"qh_temperature": 0}).status_code == 422
    assert open_client.put("/api/settings", json={"qh_cutoff": -1}).status_code == 422
    for body in (  # D329: not an ordinary number, or far beyond any use
        '{"qh_temperature": 1e999}',
        '{"qh_temperature": 10001}',
        '{"qh_cutoff": 10001}',
        '{"geometry_tolerance": 11}',
        '{"duplicate_tolerance": NaN}',
    ):
        headers = {"content-type": "application/json"}
        refused = open_client.put("/api/settings", content=body, headers=headers)
        assert refused.status_code == 422, body
    assert settings(open_client, qh_cutoff=0)["qh_cutoff"] == 0


# ---------- the Ru-CAAC example: pathways, profiles, groups (T-BR-05…09, 13; T-EN-08) ----------


def add_energies(
    client,
    node_id: str,
    energy: float,
    g_corr: float = 0.02,
    level=SVP,
    temperature: float | None = 298.15,
) -> None:
    """An optimization and a frequency record at `level`, written directly: the example's
    geometries are placeholders, and the energies only need to be distinct. The frequency
    job is at `temperature` (D160)."""
    with client.app.state.investigation.sessions.begin() as session:
        lot = levels.get_or_create(session, level)
        for index, kind in enumerate(("optimization", "frequency"), start=1):
            calc = Calculation(
                node_id=node_id,
                type=kind,
                program="Gaussian",
                level_id=lot.id,
                step_index=index,
                termination="normal",
                multiplicity=1,
            )
            session.add(calc)
            session.flush()
            calc.result = CalculationResult(
                energy=energy,
                g_corr=g_corr if kind == "frequency" else None,
                h_corr=g_corr + 0.03 if kind == "frequency" else None,
                frequencies=[120.0, 800.0, 1600.0] if kind == "frequency" else [],
                molecular_mass=300.0,
                rotational_temperatures=[0.1, 0.05, 0.04],
                symmetry_number=1,
                temperature=temperature if kind == "frequency" else None,
            )


_ENERGETIC: dict[str, tuple[Example, Path]] = {}  # per worker process; one entry once built


def energetic_template(tmp_path_factory) -> tuple[Example, Path]:
    """The example with G at def2-SVP on every node; TSs 15 kcal/mol above their neighbours.
    Built once per worker process from a copy of the example's template, into a closed folder."""
    if "built" not in _ENERGETIC:
        built, source = example_template(tmp_path_factory)
        base = tmp_path_factory.mktemp("energetic_template")
        folder = base / "inv"
        with pytest.MonkeyPatch.context() as patched:
            patched.setenv("CHEMBOOK3D_CONFIG_DIR", str(base / "config"))
            with TestClient(create_app()) as client:
                shutil.copytree(
                    source, folder, ignore=shutil.ignore_patterns(LOCK_NAME, OWNER_NAME)
                )
                response = client.post("/api/investigations/open", json={"folder": str(folder)})
                assert response.status_code == 200, response.text
                for name, node_id in built.nodes.items():
                    index = int(name[-1]) if name[-1].isdigit() else 0
                    energy = -100.0 - index * 0.004 + (0.024 if index in (2, 4) else 0.0)
                    if name.startswith("B1"):
                        energy -= 0.01  # B1 lies lower than A1 throughout
                    add_energies(client, node_id, energy)
                assert client.post("/api/investigations/close").status_code == 200
        _ENERGETIC["built"] = (built, folder)
    return _ENERGETIC["built"]


@pytest.fixture
def energetic(open_client, tmp_path, tmp_path_factory) -> Example:
    """The example with G at def2-SVP on every node, as a copy of the template in the test's own
    investigation."""
    built, template = energetic_template(tmp_path_factory)
    open_copy(open_client, template, tmp_path / "inv")
    return Example(list(built.steps), dict(built.branches), dict(built.nodes))


def svp(client) -> str:
    return level_key(client, "Gaussian B3LYP/def2SVP")


def test_branch_pathway_follows_edges_and_lineage(open_client, energetic):
    # WF-08: a branch's pathway runs from the trunk through its lineage, along edges only.
    ex = energetic
    found = get(open_client, f"/branches/{ex.branches['A1']}/pathway")
    labels = {v: k for k, v in ex.nodes.items()}
    assert [labels[i] for i in found["path"]] == [
        "T-pre",
        "A-S0",
        "A1-S1",
        "A1-S2",
        "A1-S3",
        "A1-S4",
        "A1-S5",
        "A1-S6",
    ]
    assert found["choices"] == []
    # D344: the transition between each pair of neighbours, in the pathway's order.
    edges = {
        t["id"]: (t["source_id"], t["target_id"])
        for t in get(open_client, "/canvas")["transitions"]
    }
    followed = [edges[i] for i in found["transitions"]]
    assert followed == list(zip(found["path"], found["path"][1:], strict=False))

    # At a split the pathway stops and lists the choices; it never picks one (EN-10).
    fork = post(open_client, "/pathways/extend", {"path": [ex.nodes["T-pre"]]}, status=200)
    assert [labels[i] for i in fork["path"]] == ["T-pre"]
    assert sorted(c["label"] for c in fork["choices"]) == ["A-S0", "B-S0"]


def test_extend_without_following_lists_every_way_on(open_client, energetic):
    # D189 (T-EN-46): cut back by Undo step, a pathway lists the ways on from its last node,
    # even a single one, and walks no further.
    ex = energetic
    labels = {v: k for k, v in ex.nodes.items()}
    body = {"path": [ex.nodes["A1-S1"]], "follow": False}
    single = post(open_client, "/pathways/extend", body, status=200)
    assert [labels[i] for i in single["path"]] == ["A1-S1"]
    assert [c["label"] for c in single["choices"]] == ["A1-S2"]
    assert single["closed"] is False

    def onward(label: str) -> dict:
        body = {"path": [ex.nodes[label]], "follow": False}
        return post(open_client, "/pathways/extend", body, status=200)

    fork = onward("T-pre")
    assert sorted(c["label"] for c in fork["choices"]) == ["A-S0", "B-S0"]

    # The end of a pathway lists nothing; following a choice still walks on.
    end = onward("A1-S6")
    assert end["choices"] == []
    walked = post(open_client, "/pathways/extend", {"path": [ex.nodes["A1-S1"]]}, status=200)
    assert labels[walked["path"][-1]] == "A1-S6"


def test_profile_needs_edges_and_is_not_rerouted_by_energies(open_client, energetic):
    ex = energetic
    # T-BR-08: nodes without a connecting edge cannot form a profile (INV-2).
    body = {
        "paths": [[ex.nodes["A1-S1"], ex.nodes["B1-S2"]]],
        "level": svp(open_client),
        "type": "G",
    }
    response = open_client.post("/api/energies/profile", json=body)
    assert response.status_code == 422 and "INV-2" in response.json()["detail"]

    # T-BR-09: B1-S3 lies lower than A1-S3, yet A1's profile still goes through A1-S3.
    path = get(open_client, f"/branches/{ex.branches['A1']}/pathway")["path"]
    profile = post(
        open_client,
        "/energies/profile",
        {
            "paths": [path],
            "reference_id": ex.nodes["A1-S1"],
            "level": svp(open_client),
            "type": "G",
        },
        status=200,
    )
    points = profile["profiles"][0]["points"]
    assert ex.nodes["A1-S3"] in [p["id"] for p in points]
    assert ex.nodes["B1-S3"] not in [p["id"] for p in points]
    by_label = {p["label"]: p for p in points}
    assert by_label["A1-S1"]["relative"] == 0.0
    assert by_label["A1-S2"]["relative"] == pytest.approx(0.020, abs=1e-12)
    assert by_label["A1-S2"]["is_ts"] and not by_label["A1-S3"]["is_ts"]

    # The reference must lie on a pathway (EN-8).
    body = {
        "paths": [path],
        "reference_id": ex.nodes["B1-S3"],
        "level": svp(open_client),
        "type": "G",
    }
    assert open_client.post("/api/energies/profile", json=body).status_code == 422


def test_direct_connection_is_a_no_ts_segment(open_client, energetic):
    # T-BR-13, FR-EN-09: A1-S1 → A1-S3 without a TS is drawn "no TS" in the profile.
    ex = energetic
    direct = edge(open_client, ex.nodes["A1-S1"], ex.nodes["A1-S3"])
    body = {
        "paths": [[ex.nodes["A1-S1"], ex.nodes["A1-S3"]]],
        "level": svp(open_client),
        "type": "G",
    }
    profile = post(open_client, "/energies/profile", body, status=200)["profiles"][0]
    assert profile["segments"] == [
        {"transition_id": direct["id"], "forward": True, "status": "planned", "direct": True}
    ]
    viewed = view(open_client, svp(open_client), "G")
    assert viewed["edges"][direct["id"]]["direct"] is True
    assert viewed["edges"][direct["id"]]["delta"] == pytest.approx(-0.008, abs=1e-12)


def test_group_energies_use_the_representative_only(open_client, energetic):
    ex = energetic
    members = [ex.nodes[f"{b}-S6"] for b in ("A1", "A2", "B1", "B2")]
    group = post(
        open_client,
        "/groups/reconnect",
        {"member_ids": members, "label": "G6", "outgoing": {"name": "R"}},
    )
    after = node(open_client, label="R-S0", role="minimum", branch_id=group["outgoing_branch_id"])
    add_energies(open_client, after["id"], -100.05)
    out = edge(open_client, group["id"], after["id"])
    key = svp(open_client)

    # T-BR-05: no representative, so the group's edges show n/a (EN-7).
    viewed = view(open_client, key, "G")
    assert viewed["values"][group["id"]]["value"] is None
    assert viewed["edges"][out["id"]]["delta"] is None

    # T-BR-06, T-BR-07: members can be sorted by energy (FR-GRP-03), but no view or sort
    # ever sets or changes the representative (EN-10).
    member_values = {m: viewed["values"][m]["value"] for m in members}
    lowest = min(member_values, key=member_values.get)
    assert lowest == ex.nodes["B1-S6"]
    patch(open_client, f"/groups/{group['id']}", {"representative_id": ex.nodes["A2-S6"]})
    for energy_type in ("E", "G", "G_qh"):
        view(open_client, key, energy_type)
    stored = next(x for x in get(open_client, "/groups") if x["id"] == group["id"])
    assert stored["representative_id"] == ex.nodes["A2-S6"]
    viewed = view(open_client, key, "G")
    rep = viewed["values"][group["id"]]
    assert rep["details"]["representative_id"] == ex.nodes["A2-S6"]
    assert viewed["edges"][out["id"]]["delta"] == pytest.approx(
        viewed["values"][after["id"]]["value"] - viewed["values"][ex.nodes["A2-S6"]]["value"]
    )

    # The R branch pathway starts at the group, whose incoming edges form a fork.
    found = get(open_client, f"/branches/{group['outgoing_branch_id']}/pathway")
    assert found["path"] == [group["id"], after["id"]]


def test_a_catalytic_cycle_closes_at_its_resting_state(open_client):
    # A13: a pathway may end at a node it visited, closing the cycle once.
    client = open_client
    steps = [post(client, "/steps", {"name": f"C{i}"})["id"] for i in range(4)]
    cycle = post(client, "/branches", {"name": "Cycle"})["id"]
    names = ["Rest", "TS1", "Int", "TS2"]
    ids = {}
    for i, name in enumerate(names):
        role = "transition_state" if name.startswith("TS") else "minimum"
        made = node(client, label=name, role=role, step_id=steps[i], branch_id=cycle)
        ids[name] = made["id"]
        add_energies(
            client, made["id"], -100.0 + (0.02 if role == "transition_state" else -0.005 * i)
        )
    for a, b in zip(names, names[1:], strict=False):
        edge(client, ids[a], ids[b])
    closing = edge(client, ids["TS2"], ids["Rest"])
    label = {v: k for k, v in ids.items()}

    first = post(client, "/pathways/extend", {"path": [ids["Rest"]]}, status=200)
    assert [label[i] for i in first["path"]] == [*names, "Rest"]
    assert first["closed"] is True and first["choices"] == []
    # A closed pathway is complete: extending it changes nothing.
    again = post(client, "/pathways/extend", {"path": first["path"]}, status=200)
    assert again["path"] == first["path"] and again["closed"] is True
    assert again["transitions"] == first["transitions"]
    assert first["transitions"][-1] == closing["id"] and len(first["transitions"]) == 4
    # Only the last node may return to an earlier one; no second turnover (A13).
    twice = [*first["path"], ids["TS1"]]
    response = client.post("/api/pathways/extend", json={"path": twice})
    assert response.status_code == 422 and "A13" in response.json()["detail"]

    # The branch pathway starts at the resting state; the closing edge is not the way in.
    found = get(client, f"/branches/{cycle}/pathway")
    assert found["path"] == first["path"] and found["closed"] is True

    profile = post(
        client,
        "/energies/profile",
        {"paths": [first["path"]], "level": svp(client), "type": "G"},
        status=200,
    )["profiles"][0]
    # The closing point is the resting state at its own value (A13).
    assert [p["relative"] for p in profile["points"][::4]] == [0.0, 0.0]
    assert profile["segments"][-1]["transition_id"] == closing["id"]
    assert len(profile["segments"]) == 4

    # The table still has one row per node.
    table = post(
        client,
        "/energies/table",
        {"paths": [first["path"]], "level": svp(client), "type": "G", "unit": "kcal/mol"},
        status=200,
    )
    assert [row[0] for row in table["rows"]] == names


def test_a_cyclic_branch_with_a_group_starts_at_its_first_step(open_client):
    # D221 (T-EN-51): in a branch that closes a cycle, the members of a group in its middle
    # have no arrow of their own coming in (it is drawn to the group), yet the branch's pathway
    # starts at the earliest reaction step, not at one of them.
    client = open_client
    steps = [post(client, "/steps", {"name": f"C{i}"})["id"] for i in range(4)]
    cycle = post(client, "/branches", {"name": "Cycle"})["id"]
    ids = {}
    for name, step in (("Rest", 0), ("TS1a", 1), ("TS1b", 1), ("Int", 2), ("TS2", 3)):
        role = "transition_state" if name.startswith("TS") else "minimum"
        made = node(client, label=name, role=role, step_id=steps[step], branch_id=cycle)
        ids[name] = made["id"]
    group = post(
        client,
        "/groups/reconnect",
        {"member_ids": [ids["TS1a"], ids["TS1b"]], "label": "TS1"},
    )["id"]
    edge(client, ids["Rest"], group)
    edge(client, group, ids["Int"])
    edge(client, ids["Int"], ids["TS2"])
    edge(client, ids["TS2"], ids["Rest"])

    found = get(client, f"/branches/{cycle}/pathway")
    assert found["path"] == [ids["Rest"], group, ids["Int"], ids["TS2"], ids["Rest"]]
    assert found["closed"] is True

    # An open branch whose first node is in a group no arrow comes in to still starts there.
    opened = post(client, "/branches", {"name": "Open"})["id"]
    first = node(client, label="First", step_id=steps[0], branch_id=opened)["id"]
    twin = node(client, label="Twin", step_id=steps[0], branch_id=opened)["id"]
    after = node(client, label="After", step_id=steps[1], branch_id=opened)["id"]
    start = post(client, "/groups/reconnect", {"member_ids": [first, twin], "label": "Start"})
    edge(client, start["id"], after)
    found = get(client, f"/branches/{opened}/pathway")
    assert found["path"][0] == first and found["path"][-1] == after


def test_a_branch_profile_includes_the_branchless_nodes_it_starts_and_ends_at(open_client):
    # T-EN-12, D67: IM1 is on no branch and splits into TS1-1 (branch 1) and TS1-2 (branch 2);
    # both branches end at a shared product P. Each branch's profile runs IM1 → … → P.
    client = open_client
    steps = [post(client, "/steps", {"name": n})["id"] for n in ("IM1", "TS1", "IM2", "P")]
    branches = [post(client, "/branches", {"name": f"b{n}"})["id"] for n in (1, 2)]
    ids = {"IM1": node(client, label="IM1", step_id=steps[0])["id"]}
    ids["P"] = node(client, label="P", step_id=steps[3])["id"]
    for n, branch in enumerate(branches, start=1):
        ts = node(
            client, label=f"TS1-{n}", role="transition_state", step_id=steps[1], branch_id=branch
        )
        im = node(client, label=f"IM2-{n}", step_id=steps[2], branch_id=branch)
        ids[ts["label"]], ids[im["label"]] = ts["id"], im["id"]
        edge(client, ids["IM1"], ts["id"])
        edge(client, ts["id"], im["id"])
        edge(client, im["id"], ids["P"])
    for i, record_id in enumerate(ids.values()):
        add_energies(client, record_id, -100.0 - 0.001 * i)
    label = {v: k for k, v in ids.items()}

    for n, branch in enumerate(branches, start=1):
        found = get(client, f"/branches/{branch}/pathway")
        assert [label[i] for i in found["path"]] == ["IM1", f"TS1-{n}", f"IM2-{n}", "P"]
    profile = post(
        client,
        "/energies/profile",
        {"paths": [found["path"]], "level": svp(client), "type": "G"},
        status=200,
    )["profiles"][0]
    assert profile["points"][0]["relative"] == 0.0  # IM1 is the default reference
    assert profile["points"][0]["branch_id"] is None

    # A node on another branch is still never entered.
    other = post(client, "/branches", {"name": "other"})["id"]
    before = node(client, label="pre", branch_id=other)
    edge(client, before["id"], ids["IM1"])
    assert get(client, f"/branches/{branches[0]}/pathway")["path"][0] == ids["IM1"]
    # One more node on no branch leading in is followed; two ways in are a fork, so the
    # trace stops at IM1 (EN-10: the app never chooses between them).
    first = node(client, label="R1")
    edge(client, first["id"], ids["IM1"])
    assert get(client, f"/branches/{branches[0]}/pathway")["path"][0] == first["id"]
    second = node(client, label="R2")
    edge(client, second["id"], ids["IM1"])
    assert get(client, f"/branches/{branches[0]}/pathway")["path"][0] == ids["IM1"]


def test_a_branch_profile_runs_through_every_merge_point_it_passes(open_client):
    # T-EN-13, D67: branches 1 and 2 split at IM1, merge at IM3 (no branch) and split again.
    # Each branch's profile includes both IM1 and IM3.
    client = open_client
    names = ("IM1", "TS1", "IM2", "IM3", "TS3", "IM4")
    steps = {n: post(client, "/steps", {"name": n})["id"] for n in names}
    branches = [post(client, "/branches", {"name": f"b{n}"})["id"] for n in (1, 2)]
    ids = {n: node(client, label=n, step_id=steps[n])["id"] for n in ("IM1", "IM3")}

    def chain(n: int, branch: str, first: str, second: str, start: str) -> None:
        ts = node(
            client,
            label=f"{first}-{n}",
            role="transition_state",
            step_id=steps[first],
            branch_id=branch,
        )
        im = node(client, label=f"{second}-{n}", step_id=steps[second], branch_id=branch)
        ids[ts["label"]], ids[im["label"]] = ts["id"], im["id"]
        edge(client, ids[start], ts["id"])
        edge(client, ts["id"], im["id"])

    for n, branch in enumerate(branches, start=1):
        chain(n, branch, "TS1", "IM2", "IM1")
        edge(client, ids[f"IM2-{n}"], ids["IM3"])
        chain(n, branch, "TS3", "IM4", "IM3")
    label = {v: k for k, v in ids.items()}
    for n, branch in enumerate(branches, start=1):
        found = get(client, f"/branches/{branch}/pathway")
        assert [label[i] for i in found["path"]] == [
            "IM1",
            f"TS1-{n}",
            f"IM2-{n}",
            "IM3",
            f"TS3-{n}",
            f"IM4-{n}",
        ]

    # After the merge, the way on may be a new branch; its parent says which one it continues.
    b3 = post(client, "/branches", {"name": "b3", "parent_ids": [branches[0]]})["id"]
    chain(3, b3, "TS3", "IM4", "IM3")
    label = {v: k for k, v in ids.items()}
    found = get(client, f"/branches/{b3}/pathway")
    assert [label[i] for i in found["path"]] == ["IM1", "TS1-1", "IM2-1", "IM3", "TS3-3", "IM4-3"]
    # Branch 1 now has two ways on from IM3 (its own TS3-1 and its child b3), so it stops there.
    found = get(client, f"/branches/{branches[0]}/pathway")
    assert label[found["path"][-1]] == "IM3"
    assert {label[c["node_id"]] for c in found["choices"]} == {"TS3-1", "TS3-3"}
    # A new branch with both merged branches as parents cannot tell which way it came in.
    b4 = post(client, "/branches", {"name": "b4", "parent_ids": branches})["id"]
    chain(4, b4, "TS3", "IM4", "IM3")
    label = {v: k for k, v in ids.items()}
    assert label[get(client, f"/branches/{b4}/pathway")["path"][0]] == "IM3"


def test_a_branch_profile_runs_through_a_reconnection_and_on_into_its_outgoing_branch(
    open_client,
):
    # T-EN-13, D67: IM1 (no branch) splits into branches 1 and 2, which merge by reconnecting
    # into group G with outgoing branch R. Branch 1's profile runs IM1 → TS1-1 → G → R's nodes.
    client = open_client
    names = ("IM1", "TS1", "IM2", "TS3", "IM4")
    steps = {n: post(client, "/steps", {"name": n})["id"] for n in names}
    branches = [post(client, "/branches", {"name": f"b{n}"})["id"] for n in (1, 2)]
    ids = {"IM1": node(client, label="IM1", step_id=steps["IM1"])["id"]}
    for n, branch in enumerate(branches, start=1):
        ts = node(
            client,
            label=f"TS1-{n}",
            role="transition_state",
            step_id=steps["TS1"],
            branch_id=branch,
        )
        im = node(client, label=f"IM2-{n}", step_id=steps["IM2"], branch_id=branch)
        ids[ts["label"]], ids[im["label"]] = ts["id"], im["id"]
        edge(client, ids["IM1"], ts["id"])
    group = post(
        client,
        "/groups/reconnect",
        {"member_ids": [ids["IM2-1"], ids["IM2-2"]], "label": "G", "outgoing": {"name": "R"}},
    )
    ids["G"] = group["id"]
    for n in (1, 2):
        edge(client, ids[f"TS1-{n}"], ids["G"])
    ts = node(
        client,
        label="TS3",
        role="transition_state",
        step_id=steps["TS3"],
        branch_id=group["outgoing_branch_id"],
    )
    im = node(client, label="IM4", step_id=steps["IM4"], branch_id=group["outgoing_branch_id"])
    ids["TS3"], ids["IM4"] = ts["id"], im["id"]
    edge(client, ids["G"], ts["id"])
    edge(client, ts["id"], im["id"])
    label = {v: k for k, v in ids.items()}

    for n, branch in enumerate(branches, start=1):
        found = get(client, f"/branches/{branch}/pathway")
        assert [label[i] for i in found["path"]] == [
            "IM1",
            f"TS1-{n}",
            "G",
            "TS3",
            "IM4",
        ]
    # R continues both branches, so the app cannot say which way it came in: it starts at G.
    found = get(client, f"/branches/{group['outgoing_branch_id']}/pathway")
    assert [label[i] for i in found["path"]] == ["G", "TS3", "IM4"]
    # D108: a conformer in G carries on along G's edge into R.
    found = post(client, "/pathways/extend", {"path": [ids["IM2-1"]]}, status=200)
    assert [label[i] for i in found["path"]] == ["IM2-1", "TS3", "IM4"]
    # Tracing branch 1 from TS1-1, the edge into G leads into G itself (D18); its members are
    # offered only where the pathway stops.
    found = post(
        client, "/pathways/extend", {"path": [ids["TS1-1"]], "branch_id": branches[0]}, status=200
    )
    assert [label[i] for i in found["path"]] == ["TS1-1", "G", "TS3", "IM4"]


def test_a_branch_cycle_back_to_the_trunk_and_a_fork_that_can_close_it(open_client, energetic):
    # A13: closing A1 back into the trunk keeps its pathway starting at the trunk.
    ex = energetic
    edge(open_client, ex.nodes["A1-S6"], ex.nodes["T-pre"])
    labels = {v: k for k, v in ex.nodes.items()}
    found = get(open_client, f"/branches/{ex.branches['A1']}/pathway")
    assert [labels[i] for i in found["path"]] == [
        "T-pre",
        "A-S0",
        "A1-S1",
        "A1-S2",
        "A1-S3",
        "A1-S4",
        "A1-S5",
        "A1-S6",
        "T-pre",
    ]
    assert found["closed"] is True

    # A fork lists a node already visited, so the user can close the cycle there.
    extra = node(open_client, label="A1-S7", role="minimum", branch_id=ex.branches["A1"])
    edge(open_client, ex.nodes["A1-S6"], extra["id"])
    fork = get(open_client, f"/branches/{ex.branches['A1']}/pathway")
    assert labels[fork["path"][-1]] == "A1-S6" and fork["closed"] is False
    assert sorted(c["label"] for c in fork["choices"]) == ["A1-S7", "T-pre"]


def test_energy_table_and_csv_show_the_same_values(open_client, energetic):
    # T-EN-08, FR-EN-06: columns as specified, CSV text equal to the on-screen table.
    ex = energetic
    settings(open_client, energy_unit="kcal/mol")
    path = get(open_client, f"/branches/{ex.branches['A1']}/pathway")["path"]
    body = {
        "paths": [path],
        "reference_id": ex.nodes["A-S0"],
        "level": svp(open_client),
        "type": "G",
    }
    table = post(open_client, "/energies/table", body, status=200)
    assert table["columns"] == [
        "Label",
        "Step",
        "Branch",
        "Level",
        "E (hartree)",
        "H (hartree)",
        "G 1 atm (298.15 K) (hartree)",
        "G_qh 298.15 K 100 cm-1 1 atm (hartree)",
        "Thermochemistry",  # D163
        "Free species",
        "ΔG 1 atm (kcal/mol)",
        "Check",
    ]
    assert [row[0] for row in table["rows"]][:3] == ["T-pre", "A-S0", "A1-S1"]
    a1s2 = next(row for row in table["rows"] if row[0] == "A1-S2")
    assert a1s2[1:4] == ["[2+2] TS", "A1", "Gaussian B3LYP/def2SVP"]
    assert a1s2[4] == "-99.98400000" and a1s2[6] == "-99.96400000"
    assert a1s2[9] == "" and a1s2[10] == f"{(0.024 - 0.008) * KCAL:.2f}"
    # D177: beside each row its point, branch and role, and a TS row's barrier of its step:
    # the TS less the lowest point before it since the previous TS, not the reference.
    assert len(table["points"]) == len(table["rows"])
    points = dict(zip([row[0] for row in table["rows"]], table["points"], strict=True))
    assert points["A1-S2"]["id"] == ex.nodes["A1-S2"] and points["A1-S2"]["is_ts"] is True
    assert points["A1-S2"]["branch_id"] == ex.branches["A1"]
    before = [
        float(row[10]) for row in table["rows"][: [r[0] for r in table["rows"]].index("A1-S2")]
    ]
    assert points["A1-S2"]["barrier"] == f"{float(a1s2[10]) - min(before):.2f}"
    assert points["A1-S1"]["is_ts"] is False and points["A1-S1"]["barrier"] is None
    # D181: the profile carries the same barrier, in hartree, and the point it starts from.
    profile = post(open_client, "/energies/profile", body, status=200)["profiles"][0]["points"]
    ts = next(p for p in profile if p["label"] == "A1-S2")
    start = profile[ts["step_barrier_from"]]
    assert ts["step_barrier"] == pytest.approx(ts["relative"] - start["relative"])
    assert f"{ts['step_barrier'] * KCAL:.2f}" == points["A1-S2"]["barrier"]
    assert start["relative"] == min(p["relative"] for p in profile[: profile.index(ts)])
    assert all(
        p["step_barrier"] is None and p["step_barrier_from"] is None
        for p in profile
        if not p["is_ts"]
    )

    response = open_client.post("/api/energies/table.csv", json=body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows == [table["columns"], *table["rows"]]


def test_the_barrier_of_a_step_starts_from_the_lowest_point_since_the_previous_ts():
    # D177: from the lowest point since the previous TS; unknown when one of them has no value.
    def points(*values):
        return [{"is_ts": ts, "relative": v} for ts, v in values]

    found = pathways.step_barriers(
        points((False, 0.0), (False, -2.0), (True, 17.0), (False, -6.0), (True, 4.0), (True, 9.0))
    )
    assert found == [None, None, 19.0, None, 10.0, None]
    assert pathways.step_barriers(points((True, 5.0), (False, 0.0))) == [None, None]
    assert pathways.step_barriers(points((False, None), (False, 1.0), (True, 5.0))) == [
        None,
        None,
        None,
    ]
    assert pathways.step_barriers(points((False, 1.0), (True, None))) == [None, None]
    # D181: and the point each one starts from.
    assert pathways.step_starts(points((False, 0.0), (False, -2.0), (True, 17.0), (True, 9.0))) == [
        (None, None),
        (None, None),
        (19.0, 1),
        (None, None),
    ]


def test_overlaid_profiles_share_one_reference(open_client, energetic):
    # FR-EN-05: several branches overlaid, all relative to one reference node.
    ex = energetic
    paths = [get(open_client, f"/branches/{ex.branches[b]}/pathway")["path"] for b in ("A1", "B1")]
    body = {
        "paths": paths,
        "reference_id": ex.nodes["T-pre"],
        "level": svp(open_client),
        "type": "G",
    }
    profile = post(open_client, "/energies/profile", body, status=200)
    first, second = profile["profiles"]
    assert first["points"][0]["relative"] == second["points"][0]["relative"] == 0.0
    b1_s3 = next(p for p in second["points"] if p["label"] == "B1-S3")
    a1_s3 = next(p for p in first["points"] if p["label"] == "A1-S3")
    assert b1_s3["relative"] == pytest.approx(a1_s3["relative"] - 0.01)
    assert [p["step_position"] for p in first["points"]][1:] == [1, 2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize(
    ("method", "multiplicity", "expected"),
    [
        ("RB3LYP", 1, "B3LYP"),  # the freq step of an `opt freq` job
        ("UB3LYP", 2, "B3LYP"),
        ("UB3LYP", 1, "UB3LYP"),  # broken-symmetry singlet: not the default
        ("ROB3LYP", 3, "ROB3LYP"),
        ("RHF", 1, "HF"),
        ("REVTPSSREVTPSS", 1, "REVTPSSREVTPSS"),
        ("UFF", 2, "UFF"),
        ("PBEPBE", 1, "PBEPBE"),
    ],
)
def test_default_reference_prefix_is_not_part_of_the_level(method, multiplicity, expected):
    # A12: `B3LYP opt freq` gives one level for both steps, so its G is available.
    assert levels.canonical_method(method, multiplicity) == expected


def test_a_pathway_carries_on_through_edges_drawn_to_or_from_a_group(open_client):
    # T-EN-16, D108: a group's edges count for its members and its members' edges for the group.
    client = open_client
    ids = {}
    for name in ("X", "g1", "g2", "TS", "Y", "a1", "a2", "b1", "b2"):
        role = "transition_state" if name == "TS" else "minimum"
        ids[name] = node(client, label=name, role=role)["id"]
        add_energies(client, ids[name], -100.0 + (0.02 if name == "TS" else 0.0))

    def group(label: str, members: list[str]) -> str:
        body = {"member_ids": [ids[m] for m in members], "label": label}
        return post(client, "/groups/reconnect", body)["id"]

    ids["G"] = group("G", ["g1", "g2"])
    ids["A"] = group("A", ["a1", "a2"])
    ids["B"] = group("B", ["b1", "b2"])
    edge(client, ids["X"], ids["G"])
    edge(client, ids["G"], ids["TS"])
    edge(client, ids["TS"], ids["Y"])
    edge(client, ids["a1"], ids["b1"])  # conformer to conformer, as in D66
    edge(client, ids["a2"], ids["b2"])
    label = {v: k for k, v in ids.items()}

    def extend(*path: str) -> dict:
        return post(client, "/pathways/extend", {"path": [ids[p] for p in path]}, status=200)

    # D228: an edge into a group takes the group, and the pathway goes on from it.
    found = extend("X")
    assert [label[i] for i in found["path"]] == ["X", "G", "TS", "Y"]
    assert found["choices"] == [] and found["before"] == []
    # D344: an arrow drawn to or from a group is the one the step follows.
    drawn = {
        (t["source_id"], t["target_id"]): t["id"] for t in get(client, "/canvas")["transitions"]
    }
    steps = [("X", "G"), ("G", "TS"), ("TS", "Y")]
    assert found["transitions"] == [drawn[ids[a], ids[b]] for a, b in steps]
    # Where it does not walk, the edge offers the group, not each of its members.
    stopped = post(client, "/pathways/extend", {"path": [ids["X"]], "follow": False}, status=200)
    assert [(c["label"], c["kind"]) for c in stopped["choices"]] == [("G", "group")]
    # A member carries on along its group's edges, and so does the group.
    assert [label[i] for i in extend("X", "g1")["path"]] == ["X", "g1", "TS", "Y"]
    assert [label[i] for i in extend("X", "G")["path"]] == ["X", "G", "TS", "Y"]
    # A group carries on along its members' edges to the group they lead into, so collapsed
    # groups read as one path; a member keeps to its own edges.
    assert [label[i] for i in extend("A")["path"]] == ["A", "B"]
    assert [label[i] for i in extend("a2")["path"]] == ["a2", "b2"]
    # Backwards too: the pathway may be followed against the transitions.
    reversed_path = [ids["Y"], ids["TS"], ids["g2"], ids["X"]]

    body = {"paths": [reversed_path], "level": svp(client), "type": "G"}
    profile = post(client, "/energies/profile", body, status=200)["profiles"][0]
    assert [s["forward"] for s in profile["segments"]] == [False, False, False]
    # "no TS" is judged on the pathway's points: g2 → X joins two minima, TS → g2 does not.
    assert [s["direct"] for s in profile["segments"]] == [False, False, True]

    # A member and its own group are one place, and siblings are not joined through it.
    for path in (["g1", "G"], ["g1", "g2"], ["a1", "b2"]):
        response = client.post(
            "/api/energies/profile", json={**body, "paths": [[ids[p] for p in path]]}
        )
        assert response.status_code == 422 and "INV-2" in response.json()["detail"], path


def _labelled(client, names: tuple[str, ...]) -> tuple[dict[str, str], dict[str, str]]:
    ids = {name: node(client, label=name)["id"] for name in names}
    return ids, {v: k for k, v in ids.items()}


def test_a_step_is_swapped_for_what_joins_both_its_neighbours(open_client):
    # T-EN-54, D228: X → G {g1, g2} → Y, and X → N → Y beside it; the step G can be g1, g2
    # or N, a member can be its group or its fellow, and nothing is offered twice.
    client = open_client
    ids, label = _labelled(client, ("X", "g1", "g2", "N", "Y", "Z"))
    body = {"member_ids": [ids["g1"], ids["g2"]], "label": "G"}
    ids["G"] = post(client, "/groups/reconnect", body)["id"]
    label[ids["G"]] = "G"
    for a, b in (("X", "G"), ("G", "Y"), ("X", "N"), ("N", "Y"), ("Y", "Z")):
        edge(client, ids[a], ids[b])

    def swaps(path: list[str], at: int) -> list[tuple[str, str | None, list[str]]]:
        body = {"path": [ids[p] for p in path], "at": at}
        found = post(client, "/pathways/alternatives", body, status=200)
        return [(a["label"], a["group_label"], [label[i] for i in a["path"]]) for a in found]

    assert swaps(["X", "G", "Y", "Z"], 1) == [
        ("g1", "G", ["X", "g1", "Y", "Z"]),
        ("g2", "G", ["X", "g2", "Y", "Z"]),
        ("N", None, ["X", "N", "Y", "Z"]),
    ]
    assert swaps(["X", "g2", "Y"], 1) == [
        ("G", None, ["X", "G", "Y"]),
        ("g1", "G", ["X", "g1", "Y"]),
        ("N", None, ["X", "N", "Y"]),
    ]
    # An end has one neighbour: the last step of X → N can be the group or a member.
    assert [name for name, _, _ in swaps(["X", "N"], 1)] == ["G", "g1", "g2"]
    # Nothing joins X and Z but Y, and a node already on the pathway is never offered.
    assert swaps(["X", "N", "Y", "Z"], 2) == []
    assert swaps(["X", "N", "Y", "Z"], 0) == []
    # One node alone: its group and its fellow members.
    assert [name for name, _, _ in swaps(["g1"], 0)] == ["G", "g2"]
    response = client.post("/api/pathways/alternatives", json={"path": [ids["X"]], "at": 3})
    assert response.status_code == 422


def test_a_closed_cycle_swaps_its_first_and_last_step_together(open_client):
    # T-EN-54, D228: A → B → C → A with A in a group {A, A2} that the arrows are drawn to.
    client = open_client
    ids, label = _labelled(client, ("A", "A2", "B", "C"))
    body = {"member_ids": [ids["A"], ids["A2"]], "label": "G"}
    ids["G"] = post(client, "/groups/reconnect", body)["id"]
    label[ids["G"]] = "G"
    for a, b in (("G", "B"), ("B", "C"), ("C", "G")):
        edge(client, ids[a], ids[b])
    cycle = [ids[p] for p in ("A", "B", "C", "A")]
    found = post(client, "/pathways/alternatives", {"path": cycle, "at": 3}, status=200)
    assert [[label[i] for i in a["path"]] for a in found] == [
        ["G", "B", "C", "G"],
        ["A2", "B", "C", "A2"],
    ]


def test_a_pathway_grows_at_its_start_and_against_an_arrow(open_client):
    # T-EN-55, D228: P → A → B → C, with a second way in to B (Q → B) and out of A (A → R).
    client = open_client
    ids, label = _labelled(client, ("P", "A", "B", "C", "Q", "R"))
    for a, b in (("P", "A"), ("A", "B"), ("B", "C"), ("Q", "B"), ("A", "R")):
        edge(client, ids[a], ids[b])

    def extend(path: list[str], **more) -> dict:
        body = {"path": [ids[p] for p in path], **more}
        return post(client, "/pathways/extend", body, status=200)

    def named(choices: list[dict]) -> list[tuple[str, bool]]:
        return [(c["label"], c["against"]) for c in choices]

    # One node has no direction yet: what leads in before it, what leads on after it.
    found = extend(["B"], follow=False)
    assert named(found["before"]) == [("A", False), ("Q", False)]
    assert named(found["choices"]) == [("C", False)]
    # Walking on from B does not change its start; two arrows lead in, so the start is asked.
    found = extend(["B"])
    assert [label[i] for i in found["path"]] == ["B", "C"]
    assert named(found["before"]) == [("A", False), ("Q", False)]
    # The arrow into C from B is the pathway's own; nothing else leads on or in at C.
    assert named(found["choices"]) == []
    # Growing at the start walks back while one arrow leads in: A, then P.
    found = extend(["A", "B", "C"], back=True)
    assert [label[i] for i in found["path"]] == ["P", "A", "B", "C"]
    assert found["before"] == [] and found["closed"] is False
    # With a start and an end, the arrows drawn the other way are offered too, marked: R
    # leaves the first node A, and Q leads in to the last node B.
    found = extend(["A", "B"], follow=False)
    assert named(found["before"]) == [("P", False), ("R", True)]
    assert named(found["choices"]) == [("C", False), ("Q", True)]
    # Taken against its arrow, Q → B does not lead back to B as a way on from Q.
    found = extend(["A", "B", "Q"], follow=False)
    assert named(found["choices"]) == []
    # The walk itself never takes an arrow against its direction: from Q it goes to B and C.
    assert [label[i] for i in extend(["Q"])["path"]] == ["Q", "B", "C"]
    # A node already on the pathway is never offered before its start: C → A closes the
    # cycle at the end, and is not a way in to A.
    edge(client, ids["C"], ids["A"])
    found = extend(["A", "B", "C"], follow=False)
    assert named(found["before"]) == [("P", False), ("R", True)]
    assert named(found["choices"]) == [("A", False)]
    closed = extend(["A", "B", "C", "A"])
    assert closed["closed"] is True and closed["choices"] == [] and closed["before"] == []
    # A13: an arrow from a later reaction step closes a cycle; it is not a way in. Without
    # steps C → A leads in to A like any arrow; with A first and C last it does not.
    assert named(extend(["A", "B"], follow=False)["before"]) == [
        ("P", False),
        ("C", False),
        ("R", True),
    ]
    steps = [post(client, "/steps", {"name": name})["id"] for name in ("first", "last")]
    patch(client, f"/nodes/{ids['A']}", {"step_id": steps[0]})
    patch(client, f"/nodes/{ids['C']}", {"step_id": steps[1]})
    assert named(extend(["A", "B"], follow=False)["before"]) == [("P", False), ("R", True)]
    assert [label[i] for i in extend(["A", "B"], back=True)["path"]] == ["P", "A", "B"]


def test_a_node_is_placed_after_or_before_a_pathway_along_the_arrows(open_client):
    # T-EN-65, D314 (d): P → T → A1 → A2 → A3 → {F1, F2}; D → {E1, E2} → Z; S → M {m1, m2} → H;
    # C1 → C2 → C3 → C1.
    client = open_client
    names = ("P", "T", "A1", "A2", "A3", "F1", "F2", "X", "D", "E1", "E2", "Z", "S", "H")
    ids, label = _labelled(client, names + ("m1", "m2", "C1", "C2", "C3"))
    ids["M"] = label_group = post(
        client, "/groups/reconnect", {"member_ids": [ids["m1"], ids["m2"]]}
    )["id"]
    label[label_group] = "M"
    links = "P T,T A1,A1 A2,A2 A3,A3 F1,A3 F2,D E1,D E2,E1 Z,E2 Z,S M,M H,C1 C2,C2 C3,C3 C1"
    for pair in links.split(","):
        a, b = pair.split()
        edge(client, ids[a], ids[b])

    def placed(path: list[str], node: str) -> tuple[list[str] | None, list[str] | None, str | None]:
        body = {"paths": [{"path": [ids[p] for p in path]}], "node_id": ids[node]}
        found = post(client, "/pathways/placements", body, status=200)[0]
        names = lambda ids_: None if ids_ is None else [label[i] for i in ids_]  # noqa: E731
        return names(found["after"]), names(found["before"]), found["why"]

    # Joined to the last step by an arrow: just the node. Joined to the first: before it.
    assert placed(["T", "A1"], "A2") == (["A2"], None, None)
    assert placed(["T", "A1"], "P") == (None, ["P"], None)
    # Further on with no fork between: the steps between come with it, up to the node.
    assert placed(["T", "A1"], "A3") == (["A2", "A3"], None, None)
    assert placed(["A2", "A3"], "P") == (None, ["P", "T", "A1"], None)
    # Past a fork, and an unconnected node, fit neither way and say why.
    assert placed(["T", "A1"], "F1")[2] == "No arrows lead from “A1” to “F1” without a fork"
    assert placed(["T", "A1"], "X") == (
        None,
        None,
        "No arrows lead from “A1” to “X” without a fork",
    )
    # A node already on the pathway does not fit; two ways to one node is refused.
    assert placed(["T", "A1"], "A1")[2] == "“A1” is already on the pathway"
    assert placed(["D"], "Z") == (
        None,
        None,
        "“Z” is reached more than one way from “D”",
    )
    assert placed(["D"], "E1")[0] == ["E1"]
    # A closed pathway takes nothing.
    assert placed(["C1", "C2", "C3", "C1"], "X") == (None, None, "The cycle is closed")
    # A member is placed as that member, a group as the group, a node past it with the group.
    assert placed(["S"], "m1")[0] == ["m1"]
    assert placed(["S"], "M")[0] == ["M"]
    assert placed(["S"], "H")[0] == ["M", "H"]


def test_a_group_whose_representative_is_a_ts_counts_as_a_ts(open_client):
    # T-EN-17, D111: a group stands for its representative, so with a TS as representative
    # its profile point is a TS and its edges are not "no TS".
    client = open_client
    ids = {}
    for name in ("X", "ts1", "ts2", "Y"):
        role = "minimum" if name in ("X", "Y") else "transition_state"
        ids[name] = node(client, label=name, role=role)["id"]
        add_energies(client, ids[name], -100.0)
    group = post(client, "/groups/reconnect", {"member_ids": [ids["ts1"], ids["ts2"]]})
    into = edge(client, ids["X"], group["id"])
    edge(client, group["id"], ids["Y"])
    body = {"paths": [[ids["X"], group["id"], ids["Y"]]], "level": svp(client), "type": "G"}

    def shown() -> tuple[list[bool], list[bool], bool]:
        profile = post(client, "/energies/profile", body, status=200)["profiles"][0]
        canvas = {t["id"]: t for t in get(client, "/transitions")}
        return (
            [p["is_ts"] for p in profile["points"]],
            [s["direct"] for s in profile["segments"]],
            canvas[into["id"]]["direct"],
        )

    # With no representative the group is not a TS (and has no value, EN-7).
    assert shown() == ([False, False, False], [True, True], True)
    patch(client, f"/groups/{group['id']}", {"representative_id": ids["ts2"]})
    assert shown() == ([False, True, False], [False, False], False)


def test_a_way_is_valued_as_the_profile_will_be_after_its_click(open_client):
    # T-EN-70, A247. Cycle R -(+S)-> I1 -> I2 -(-P)-> R, so I2 can be the next step of [R, I1]
    # or come before it; I1 → TS → Y (no energy) and I1 → Z (atoms no free species explains).
    client = open_client

    def made(label: str, atoms: str, energy: float | None, **more) -> str:
        lines = [f"{element} {i} 0 0" for i, element in enumerate(atoms.split())]
        coordinates = "\n".join([str(len(lines)), "x", *lines])
        found = node(client, label=label, charge=0, multiplicity=1, xyz=coordinates, **more)
        if energy is not None:
            add_energies(client, found["id"], energy)
        return found["id"]

    r = made("R", "He", -10.0)
    i1 = made("I1", "He H H", -11.005)
    i2 = made("I2", "He H H", -11.03)
    ts = made("TS", "He H H", -10.98, role="transition_state")
    y = made("Y", "He H H", None)
    z = made("Z", "He H H He", -12.0)
    s = made("S", "H H", -1.0, kind="species")
    p = made("P", "H H", -1.05, kind="species")
    joined, _, left = (edge(client, a, b) for a, b in ((r, i1), (i1, i2), (i2, r)))
    for arrow, species, direction in ((joined, s, "joins"), (left, p, "leaves")):
        body = {"species_id": species, "direction": direction, "count": 1}
        put(client, f"/transitions/{arrow['id']}/species", body)
    for a, b in ((i1, ts), (ts, y), (i1, z)):
        edge(client, a, b)
    body = {"reference_id": r, "level": svp(client), "type": "G"}

    def profile(paths: list, **more) -> dict:
        return post(client, "/energies/profile", {**body, "paths": paths, **more}, status=200)

    def after_click(path: list, side: str) -> list:
        back = side == "before"
        return post(client, "/pathways/extend", {"path": path, "back": back}, status=200)["path"]

    def check(drawn: list, ways: list) -> list:
        """Each way (replaces, pathway with the node added, side), against the profile the
        click gives; returns the added nodes' points."""
        asked = [{"replaces": at, "path": path, "follow": side} for at, path, side in ways]
        found = profile(drawn, candidates=asked)
        answers = found.pop("candidates")
        assert found == profile(drawn)  # the pathways' own answer is untouched
        added = []
        for (at, path, side), answer in zip(ways, answers, strict=True):
            place = len(drawn) if at is None else at
            shown = [*drawn[:place], after_click(path, side), *drawn[place + 1 :]]
            real = profile(shown)["profiles"][place]["points"]
            assert answer["points"] == real
            added.append(real[len(path) - 1 if side == "after" else len(real) - len(path)])
        return added

    # Both directions of the cycle at once: neither takes I2's free species from the other.
    after, before = check([[r, i1]], [(0, [r, i1, i2], "after"), (0, [i2, r, i1], "before")])
    assert after["relative"] - before["relative"] == pytest.approx(-0.05)  # one turnover apart
    # Two drawn pathways sharing I1; a TS next; a hidden pathway's way (nothing replaced).
    _, turn, hidden = check(
        [[r, i1], [i1, ts]],
        [(0, [r, i1, i2], "after"), (1, [i1, ts, y], "after"), (None, [i2, r], "before")],
    )
    assert turn["relative"] is None and turn["value"] is None
    assert hidden["relative"] is not None
    barrier, other = check([[r, i1]], [(0, [r, i1, ts], "after"), (0, [r, i1, z], "after")])
    assert barrier["is_ts"] is True and barrier["relative"] is not None  # walked on to Y
    assert other["mismatch"] and other["relative"] is None
    # A candidate that fails says why and leaves the rest; the reference may be on one alone.
    broken, fine = profile(
        [[i1, ts]],
        candidates=[{"replaces": 0, "path": [r, y]}, {"replaces": 0, "path": [r, i1, ts]}],
    )["candidates"]
    assert "No transition joins" in broken["error"]
    assert fine["points"][0]["relative"] == 0.0
