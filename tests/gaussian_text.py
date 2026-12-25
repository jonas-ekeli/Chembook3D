"""Small synthetic Gaussian outputs for import tests, in the layout Gaussian 16 prints.

Real files (tests/fixtures/gaussian, public samples) cover the full format; these cover cases
the samples do not have, such as a geometry moved on purpose, or a --Link1-- chain with a
custom GenECP basis set and dispersion parameters set by IOps (D59), the way Jonas runs his
jobs. Run `python -m tests.gaussian_text <folder>` to write the custom-basis files for the UI
tests.
"""

import math
import re
import sys
from pathlib import Path

WATER = [
    ("O", 8, 0.000000, 0.000000, 0.117300),
    ("H", 1, 0.000000, 0.757200, -0.469200),
    ("H", 1, 0.000000, -0.757200, -0.469200),
]
DASHES = " " + "-" * 69


def moved(atoms, dz):
    """The same atoms with the first one shifted along z (changes the shape, not a rotation)."""
    first = atoms[0]
    return [(first[0], first[1], first[2], first[3], first[4] + dz), *atoms[1:]]


def orientation(atoms) -> list[str]:
    lines = [
        "                          Input orientation:                          ",
        DASHES,
        " Center     Atomic      Atomic             Coordinates (Angstroms)",
        " Number     Number       Type             X           Y           Z",
        DASHES,
    ]
    for n, (_, number, x, y, z) in enumerate(atoms, start=1):
        lines.append(f" {n:6d} {number:10d} {0:11d} {x:15.6f} {y:11.6f} {z:11.6f}")
    lines.append(DASHES)
    return lines


def with_standard(text: str) -> str:
    """D325: an output printing both orientations: the tables of `text`, which its normal modes
    fit, become the standard orientation, after an input orientation turned by 120° about the
    diagonal (x, y, z → y, z, x, which rounds nothing and mirrors nothing)."""
    lines, out = text.splitlines(), []
    for table in re.split(r"(?m)^(?= +Input orientation:)", "\n".join(lines) + "\n"):
        rows = table.splitlines()
        if rows and rows[0].strip() == "Input orientation:":
            end = rows.index(DASHES, 5) + 1
            out += rows[:5]
            for row in rows[5 : end - 1]:
                x, y, z = map(float, row[30:].split())
                out.append(f"{row[:30]} {y:15.6f} {z:11.6f} {x:11.6f}")
            out += [DASHES, rows[0].replace("Input", "Standard"), *rows[1:]]
        else:
            out += rows
    return "\n".join(out) + "\n"


def frequency_block(frequencies, natoms) -> list[str]:
    lines = []
    for start in range(0, len(frequencies), 3):
        chunk = frequencies[start : start + 3]
        lines.append(" " + "".join(f"{start + i + 1:>23d}" for i in range(len(chunk))))
        lines.append(" " + "".join(f"{'A':>23}" for _ in chunk))
        lines.append(" Frequencies --" + "".join(f"{f:>23.4f}" for f in chunk))
        lines.append(" Red. masses --" + "".join(f"{1.0:>23.4f}" for _ in chunk))
        lines.append(" Frc consts  --" + "".join(f"{1.0:>23.4f}" for _ in chunk))
        lines.append(" IR Inten    --" + "".join(f"{1.0:>23.4f}" for _ in chunk))
        lines.append("  Atom  AN" + "      X      Y      Z  " * len(chunk))
        for atom in range(1, natoms + 1):
            lines.append(f" {atom:5d} {8:3d}" + "   0.00   0.00   0.10  " * len(chunk))
    return lines


THERMO = """ Temperature   298.150 Kelvin.  Pressure   1.00000 Atm.
 Molecular mass:    18.01056 amu.
 Rotational symmetry number  2.
 Rotational temperatures (Kelvin)     40.05000    20.12000    13.39000
 Zero-point correction=                           0.021000 (Hartree/Particle)
 Thermal correction to Energy=                    0.023900
 Thermal correction to Enthalpy=                  0.024800
 Thermal correction to Gibbs Free Energy=         0.003400
 Sum of electronic and zero-point Energies=            -76.387900
 Sum of electronic and thermal Energies=               -76.385000
 Sum of electronic and thermal Enthalpies=             -76.384100
 Sum of electronic and thermal Free Energies=          -76.405500"""


def step(
    route,
    geometries,
    energy=-76.4089,
    *,
    title="water",
    charge=0,
    multiplicity=1,
    converged=None,
    frequencies=None,
    terminate=True,
    internal=False,
    body=(),
    after=(),
    thermo=THERMO,
    spin=None,
    excited=None,
) -> str:
    """One job step. `spin` prints ⟨S²⟩ after every SCF as an unrestricted job does (D162):
    a (before, after) annihilation pair, or a list of pairs, one per structure; `after` None
    prints only the summary line. `excited` prints an excited state's total after every SCF
    (D327): (its name, one energy per structure, None where the job was cut off)."""
    lines = [
        " Link1:  Proceeding to internal job step number  2."
        if internal
        else " Entering Link 1 = /g16/l1.exe PID=     1.",
        DASHES,
        f" {route}",
        DASHES,
        " 1/18=20,19=15/1;",
        " " + "-" * len(title),
        f" {title}",
        " " + "-" * len(title),
        " Symbolic Z-matrix:",
        f" Charge = {charge:2d} Multiplicity = {multiplicity}",
        *body,
    ]
    pairs = spin if isinstance(spin, list) else [spin] * len(geometries)
    name, totals = excited or ("", [None] * len(geometries))
    for atoms, pair, total in zip(geometries, pairs, totals, strict=True):
        lines += orientation(atoms)
        lines.append(f" SCF Done:  E(RB3LYP) =  {energy:.8f}     A.U. after   10 cycles")
        if pair is not None:
            lines += spin_lines(*pair)
        if total is not None:
            lines += [
                " This state for optimization and/or second-order correction.",
                f" Total Energy, {name} =  {total:.9f}    ",
                " Copying the excited state density for this state as the 1-particle density.",
            ]
    if converged:
        lines += [" Optimization completed.", "    -- Stationary point found."]
    if frequencies:
        lines += frequency_block(frequencies, len(geometries[-1]))
        lines += thermo.splitlines()
    lines += after
    if terminate:
        lines.append(" Normal termination of Gaussian 16 at Tue Sep 29 12:00:00 2026.")
    return "\n".join(lines) + "\n"


def spin_lines(before: float, after: float | None) -> list[str]:
    """D162: what Gaussian 16 prints after an unrestricted SCF."""
    lines = [
        f" <Sx>= 0.0000 <Sy>= 0.0000 <Sz>= 0.5000 <S**2>= {before:.4f} S= 0.5000",
        " <L.S>= 0.000000000000E+00",
    ]
    if after is not None:
        lines += [
            " Annihilation of the first spin contaminant:",
            f" S**2 before annihilation{before:>11.4f},   after{after:>10.4f}",
        ]
    return lines


def output(*steps: str) -> str:
    header = " Entering Gaussian System, Link 0=g16\n Gaussian 16:  ES64L-G16RevC.01  3-Jul-2019\n"
    return header + "".join(steps)


def opt_freq(start, end, energy=-76.4089, frequencies=(1650.0, 3700.0, 3800.0)) -> str:
    """A compound `opt freq` job: the optimization, then the frequency job as internal step 2.
    A transition state's gets an imaginary mode on top: `frequencies=TS_FREQUENCIES`."""
    return output(
        step("#P B3LYP/6-31G(d) Opt Freq", [start, end], energy, converged=True, terminate=False),
        step(
            "#P Geom=AllCheck Guess=TCheck SCRTyp=Grad RB3LYP/6-31G(d) Freq",
            [end],
            energy,
            frequencies=list(frequencies),
            internal=True,
        ),
    )


def convergence_table(stationary: bool) -> list[str]:
    """D158: the check Gaussian prints after a frequency job; not met, the maximum
    displacement says NO and no stationary point is found (as in aziridinium-phos-full-c1)."""
    lines = [
        "         Item               Value     Threshold  Converged?",
        " Maximum Force            0.000001     0.000015     YES",
        " RMS     Force            0.000000     0.000010     YES",
        " Maximum Displacement     0.000083     0.000060     " + ("YES" if stationary else "NO "),
        " RMS     Displacement     0.000018     0.000040     YES",
        " Predicted change in Energy=-6.884102D-11",
    ]
    if stationary:
        lines += [" Optimization completed.", "    -- Stationary point found."]
    return lines


# The water modes with an imaginary one first (not a real water TS: what a TS's job prints).
TS_FREQUENCIES = (-500.0, 1650.0, 3700.0, 3800.0)


def single_point(atoms, route="#P B3LYP/def2TZVP SP", energy=-76.45) -> str:
    return output(step(route, [atoms], energy))


def solvent_line(name: str, epsilon: float) -> str:
    """D327: the solvent as Gaussian 16's PCM summary prints it."""
    return f" Solvent              : {name}, Eps={epsilon:11.6f} Eps(inf)={2.0:11.6f}"


TD_TOTAL = "E(TD-HF/TD-DFT)"
TDA_TOTAL = "E(CIS/TDA)"


def td_opt_freq(
    start, end, words="TD=(NStates=3,Root=1)", name=TD_TOTAL, totals=(-76.14, -76.15), again=True
) -> str:
    """D327: an excited-state `opt freq` whose ground-state SCF energy is -76.4; `again`: the
    frequency step's own route repeats TD."""
    freq = "#P Geom=AllCheck Guess=TCheck SCRTyp=Grad RB3LYP/6-31G(d) Freq"
    return output(
        step(
            f"#P B3LYP/6-31G(d) {words} Opt Freq", [start, end], -76.4, converged=True,
            terminate=False, excited=(name, totals),
        ),
        step(
            f"{freq} {words}" if again else freq, [end], -76.4,
            frequencies=[1650.0, 3700.0, 3800.0], internal=True, excited=(name, totals[-1:]),
        ),
    )  # fmt: skip


# ---------- a linear molecule (D164) ----------

# CO2 at a B3LYP-like geometry and frequencies: D*H, σ = 2, 3N − 5 = 4 modes, one rotational
# temperature. The printed thermochemistry is computed here from the textbook rigid-rotor,
# harmonic-oscillator formulas with CODATA 2018 constants, independently of
# `chembook3d.thermochem`, in the form Gaussian prints it (1 atm, 6 decimals in hartree).
CO2 = [
    ("C", 6, 0.000000, 0.000000, 0.000000),
    ("O", 8, 0.000000, 0.000000, 1.169000),
    ("O", 8, 0.000000, 0.000000, -1.169000),
]
CO2_FREQUENCIES = (640.5, 640.5, 1372.5, 2436.0)
CO2_ENERGY = -188.580900
CO2_MASS = 43.98983  # amu, 12C and 16O
CO2_ROTATIONAL_TEMPERATURE = 0.56130  # K


def rrho_linear(
    frequencies,
    mass,
    rotational_temperature,
    symmetry_number,
    multiplicity=1,
    temperature=298.15,
) -> dict[str, float]:
    """Corrections in hartree of a linear molecule at 1 atm: zpe, e_corr, h_corr, g_corr."""
    k, h, c = 1.380649e-23, 6.62607015e-34, 2.99792458e10  # J/K, J s, cm/s
    avogadro, amu, hartree = 6.02214076e23, 1.66053906660e-27, 4.3597447222071e-18
    r = k * avogadro  # J/(mol K)
    per_mol = hartree * avogadro  # J/mol per hartree
    t = temperature
    thetas = [h * c * f / k for f in frequencies]
    zpe = sum(r * theta / 2 for theta in thetas)
    e_vib = sum(r * theta * (0.5 + 1 / (math.exp(theta / t) - 1)) for theta in thetas)
    s_vib = sum(
        r * ((theta / t) / (math.exp(theta / t) - 1) - math.log(1 - math.exp(-theta / t)))
        for theta in thetas
    )
    q_trans = (2 * math.pi * mass * amu * k * t / h**2) ** 1.5 * k * t / 101325.0
    s_trans = r * (math.log(q_trans) + 2.5)
    s_rot = r * (math.log(t / (symmetry_number * rotational_temperature)) + 1)
    s_elec = r * math.log(multiplicity)
    e_corr = 1.5 * r * t + r * t + e_vib
    h_corr = e_corr + r * t
    g_corr = h_corr - t * (s_trans + s_rot + s_vib + s_elec)
    return {
        "zpe": zpe / per_mol,
        "e_corr": e_corr / per_mol,
        "h_corr": h_corr / per_mol,
        "g_corr": g_corr / per_mol,
    }


def linear_thermo(energy, mass, rotational_temperature, symmetry_number, frequencies) -> str:
    """Gaussian's thermochemistry block for a linear molecule (one rotational temperature)."""
    v = rrho_linear(frequencies, mass, rotational_temperature, symmetry_number)
    pad = " " * 27
    return "\n".join(
        [
            " Temperature   298.150 Kelvin.  Pressure   1.00000 Atm.",
            f" Molecular mass:    {mass:.5f} amu.",
            f" Rotational symmetry number  {symmetry_number}.",
            f" Rotational temperature (Kelvin)      {rotational_temperature:.5f}",
            f" Rotational constant (GHZ):          {rotational_temperature * 20.836619:.6f}",
            f" Zero-point correction={pad}{v['zpe']:.6f} (Hartree/Particle)",
            f" Thermal correction to Energy=                    {v['e_corr']:.6f}",
            f" Thermal correction to Enthalpy=                  {v['h_corr']:.6f}",
            f" Thermal correction to Gibbs Free Energy=         {v['g_corr']:.6f}",
            f" Sum of electronic and zero-point Energies=          {energy + v['zpe']:.6f}",
            f" Sum of electronic and thermal Energies=             {energy + v['e_corr']:.6f}",
            f" Sum of electronic and thermal Enthalpies=           {energy + v['h_corr']:.6f}",
            f" Sum of electronic and thermal Free Energies=        {energy + v['g_corr']:.6f}",
        ]
    )


def co2_freq(point_group="D*H", symmetry_number=2) -> str:
    """A CO2 frequency job (D164). `symmetry_number=1` with `point_group="C*V"` stands in for
    an unsymmetric linear molecule such as CO or HCl with the same numbers."""
    return output(
        step(
            "#P B3LYP/6-31G(d) Freq",
            [CO2],
            CO2_ENERGY,
            title="carbon dioxide",
            frequencies=list(CO2_FREQUENCIES),
            body=[f" Full point group                 {point_group}     NOp   4"],
            thermo=linear_thermo(
                CO2_ENERGY,
                CO2_MASS,
                CO2_ROTATIONAL_TEMPERATURE,
                symmetry_number,
                CO2_FREQUENCIES,
            ),
        )
    )


# ---------- counterpoise and ONIOM (D161) ----------

# A hydrogen-bonded water dimer: the donor's O-H points at the acceptor's O.
WATER_DIMER = [
    ("O", 8, -1.551007, -0.114520, 0.000000),
    ("H", 1, -1.934259, 0.762503, 0.000000),
    ("H", 1, -0.599677, 0.040712, 0.000000),
    ("O", 8, 1.350625, 0.111469, 0.000000),
    ("H", 1, 1.680398, -0.373741, -0.758561),
    ("H", 1, 1.680398, -0.373741, 0.758561),
]
DIMER_ENERGY = -152.9050  # the complex in its own basis set
# Each fragment in the complex's basis set (DCBS, ghost atoms on the other) and in its own
# (MCBS): BSSE = (−76.4510 + 76.4520) + (−76.4500 + 76.4515) = 0.0025 hartree.
FRAGMENT_ENERGIES = {"DCBS": (-76.4520, -76.4515), "MCBS": (-76.4510, -76.4500)}
DIMER_BSSE = 0.0025
DIMER_CORRECTED = DIMER_ENERGY + DIMER_BSSE  # −152.9025


def fragment_orientation(atoms, fragment: list[int]) -> list[str]:
    """The structure of one counterpoise fragment, the other fragment's atoms as ghosts
    (atomic number 0), in case Gaussian prints it."""
    return orientation(
        [(e, n if i in fragment else 0, x, y, z) for i, (e, n, x, y, z) in enumerate(atoms, 1)]
    )


def counterpoise_lines(
    corrected=DIMER_CORRECTED,
    bsse=DIMER_BSSE,
    *,
    g16=True,
    fragment_structures=False,
    cut_off=False,
) -> list[str]:
    """What a Counterpoise=2 job prints after the complex's SCF: each fragment's DCBS and MCBS
    SCF, then the corrected total and the BSSE; Gaussian 16's layout, or the
    `Counterpoise: corrected energy =` lines of earlier versions with `g16=False`. With
    `cut_off` the file ends after the last fragment's SCF."""
    lines = []
    for kind in ("DCBS", "MCBS"):
        for n, energy in enumerate(FRAGMENT_ENERGIES[kind], start=1):
            lines.append(f" Counterpoise: doing {kind} calculation for fragment {n:3d}")
            if fragment_structures:
                lines += fragment_orientation(WATER_DIMER, [1, 2, 3] if n == 1 else [4, 5, 6])
            lines.append(f" SCF Done:  E(RB3LYP) =  {energy:.9f}     A.U. after    9 cycles")
    if cut_off:
        return lines
    if g16:
        fragments = sum(FRAGMENT_ENERGIES["MCBS"])
        raw = (corrected - bsse - fragments) * 627.5095
        return lines + [
            f" Counterpoise corrected energy = {corrected:20.12f}",
            f"                  BSSE energy = {bsse:20.12f}",
            f"             sum of fragments = {fragments:20.12f}",
            f"          complexation energy = {raw:9.2f} kcal/mole (raw)",
            f"          complexation energy = {raw + bsse * 627.5095:9.2f} kcal/mole (corrected)",
        ]
    return lines + [
        f" Counterpoise: corrected energy = {corrected:20.12f}",
        f" Counterpoise: BSSE energy = {bsse:20.12f}",
    ]


FRAGMENT_CHARGES = [
    " Charge =  0 Multiplicity = 1 in supermolecule",
    " Charge =  0 Multiplicity = 1 in fragment      1.",
    " Charge =  0 Multiplicity = 1 in fragment      2.",
]


def counterpoise_sp(route="#P B3LYP/6-31G(d) Counterpoise=2", atoms=None, **options) -> str:
    """A Counterpoise=2 single point on the water dimer (Gaussian 16 layout)."""
    cut_off = options.get("cut_off", False)
    return output(
        step(
            route,
            [atoms or WATER_DIMER],
            DIMER_ENERGY,
            title="water dimer",
            body=FRAGMENT_CHARGES[1:],
            after=counterpoise_lines(**options),
            terminate=not cut_off,
        )
    )


# ONIOM(B3LYP/6-31G(d):UFF) on the dimer, the donor water as the model system: each layer's
# energy, then the extrapolation E = E(high, model) − E(low, model) + E(low, real).
ONIOM_ROUTE = "#P ONIOM(B3LYP/6-31G(d):UFF) Opt Freq"
ONIOM_LAYERS = (-76.4089, 0.0071, 0.0115)  # high model, low model, low real


def oniom_energy(layers=ONIOM_LAYERS) -> float:
    return layers[0] - layers[1] + layers[2]


def oniom_lines(layers=ONIOM_LAYERS, extrapolated=True) -> list[str]:
    """What an ONIOM job prints for one structure, as Gaussian 16 does."""
    high, low_model, low_real = layers
    lines = [
        " ONIOM: generating point  1 -- high level on model system.",
        f" SCF Done:  E(RB3LYP) =  {high:.9f}     A.U. after   10 cycles",
        " ONIOM: generating point  2 -- low  level on model system.",
        f" Energy= {low_model:.12f} NIter=   0.",
        " ONIOM: generating point  3 -- low  level on real  system.",
        f" Energy= {low_real:.12f} NIter=   0.",
    ]
    if extrapolated:
        lines += [
            " ONIOM: Integrating ONIOM extrapolation.",
            " ONIOM: calculating energy.",
            f" ONIOM: gridpoint  1 method:  high   system:  model energy: {high:20.12f}",
            f" ONIOM: gridpoint  2 method:  low    system:  model energy: {low_model:20.12f}",
            f" ONIOM: gridpoint  3 method:  low    system:  real  energy: {low_real:20.12f}",
            f" ONIOM: extrapolated energy = {oniom_energy(layers):20.12f}",
        ]
    return lines


ONIOM_CHARGES = [
    " Charge =  0 Multiplicity = 1 for low   level calculation on real  system.",
    " Charge =  0 Multiplicity = 1 for high  level calculation on model system.",
    " Charge =  0 Multiplicity = 1 for low   level calculation on model system.",
]


def oniom_step(route, geometries, layers, *, converged=None, frequencies=None, internal=False):
    """One ONIOM job step: per structure its orientation and each layer's energy (`layers`
    one tuple per structure; None for a structure whose extrapolation was cut off)."""
    lines = [
        " Link1:  Proceeding to internal job step number  2."
        if internal
        else " Entering Link 1 = /g16/l1.exe PID=     1.",
        DASHES,
        f" {route}",
        DASHES,
        " 1/18=20,19=15/1;",
        " -----------",
        " water dimer",
        " -----------",
        " Symbolic Z-matrix:",
        *ONIOM_CHARGES,
    ]
    for atoms, layer in zip(geometries, layers, strict=True):
        lines += orientation(atoms)
        lines += oniom_lines(layer or ONIOM_LAYERS, extrapolated=layer is not None)
    if converged:
        lines += [" Optimization completed.", "    -- Stationary point found."]
    if frequencies:
        lines += frequency_block(frequencies, len(geometries[-1]))
        lines += THERMO.splitlines()
    if layers[-1] is not None:
        lines.append(" Normal termination of Gaussian 16 at Tue Sep 29 12:00:00 2026.")
    return "\n".join(lines) + "\n"


def oniom_opt_freq() -> str:
    """An ONIOM `opt freq`: two structures, then the frequency step, whose route Gaussian
    writes with RB3LYP inside the layers."""
    end = moved(WATER_DIMER, 0.01)
    second = (-76.4100, 0.0070, 0.0110)
    return output(
        oniom_step(ONIOM_ROUTE, [WATER_DIMER, end], [ONIOM_LAYERS, second], converged=True),
        oniom_step(
            "#P Geom=AllCheck Guess=TCheck SCRTyp=Grad ONIOM(RB3LYP/6-31G(d):UFF) Freq",
            [end],
            [second],
            frequencies=[60.0, 1650.0, 3700.0],
            internal=True,
        ),
    )


# ---------- custom basis sets and IOp dispersion (D59) ----------

METHYL_IODIDE = [
    ("C", 6, 0.000000, 0.000000, -1.810000),
    ("H", 1, 0.000000, 1.030000, -2.170000),
    ("H", 1, 0.892000, -0.515000, -2.170000),
    ("H", 1, -0.892000, -0.515000, -2.170000),
    ("I", 53, 0.000000, 0.000000, 0.340000),
]
# D3M(BJ) parameters for PBE (Smith et al., J. Phys. Chem. Lett. 2016, 7, 2197) as IOps.
GD3MBJ_IOPS = "IOp(3/174=1000000,3/175=358940,3/177=12092,3/178=5938951)"


def _d(value: float) -> str:
    return f"{value:.10E}".replace("E", "D")


def basis_block(atoms, scale: float) -> list[str]:
    """A `General basis read from cards` block; `scale` tells the DZ and QZ sets apart."""
    lines = [" General basis read from cards:  (5D, 7F)"]
    for n, (_, number, *_) in enumerate(atoms, start=1):
        lines.append(f" Centers:{n:8d}")
        for shell, exponents in (("S", (40.0, 6.0, 1.2)), ("P", (3.0, 0.6))):
            lines.append(f" {shell} {len(exponents)} 1.000")
            for k, exponent in enumerate(exponents):
                value = exponent * number * scale
                coefficient = _d(0.3 + 0.1 * k)
                lines.append(f"     Exponent= {_d(value):>17} Coefficients= {coefficient:>17}")
        lines.append(" ****")
    return lines


def ecp_block(atoms) -> list[str]:
    """`Pseudopotential Parameters`: an ECP on iodine, none on the other centres."""
    rule = " " + "=" * 102
    lines = [
        "                                       Pseudopotential Parameters",
        rule,
        "  Center     Atomic      Valence      Angular      Power",
        "  Number     Number     Electrons     Momentum     of R      Exponent        Coefficient",
        rule,
    ]
    for n, (_, number, *_) in enumerate(atoms, start=1):
        if number < 37:
            lines += [f" {n:4d} {number:10d}", " " * 35 + "No pseudopotential on this center."]
        else:
            lines += [
                f" {n:4d} {number:10d} {number - 28:10d}",
                " " * 42 + "F and up",
                " " * 53 + "2      1.0000000        0.0000000",
            ]
    return lines + [rule]


def custom_chain(ts: bool = False) -> str:
    """Five --Link1-- steps as in Jonas's runs: an HF guess that prints the GenECP basis, a
    PBE single point, a stability check, the optimization (or TS search) and the frequency
    job; steps 2-5 read the basis from the checkpoint (ChkBasis) and set the dispersion by
    IOps."""
    start = METHYL_IODIDE
    end = moved(METHYL_IODIDE, 0.02 if ts else -0.25)
    pbe = f"#P PBEPBE/ChkBasis Geom=AllCheck Guess=Read EmpiricalDispersion=GD3BJ {GD3MBJ_IOPS}"
    opt = "Opt=(TS,CalcFC,NoEigenTest) IOp(1/8=2)" if ts else "Opt=Tight"
    frequencies = [-420.5, 60.0, 180.0, 540.0, 880.0, 1250.0, 1420.0, 2950.0, 3050.0]
    if not ts:
        frequencies[0] = 45.0
    kind = "TS" if ts else "MIN"
    return output(
        step(
            "#P HF/GenECP Pseudo=Read SCF=Tight",
            [start],
            -52.10,
            title="Step 1 - HF guess modDZ",
            body=basis_block(start, 1.0) + ecp_block(start),
        ),
        step(f"{pbe} SP", [start], -52.40, title="Step 2 - PBEPBE-GD3MBJ modDZ"),
        step(f"{pbe} Stable=Opt", [start], -52.40, title="Step 3 - Stable PBEPBE-GD3MBJ modDZ"),
        step(
            f"{pbe} {opt}",
            [start, end],
            -52.45,
            title=f"Step 4 - GeomOpt ({kind}) PBEPBE-GD3MBJ modDZ",
            converged=True,
        ),
        step(
            f"{pbe} Freq",
            [end],
            -52.45,
            title="Step 5 - Freq PBEPBE-GD3MBJ modDZ",
            frequencies=frequencies,
        ),
    )


def custom_single_point() -> str:
    """A separate single point on the chain's final geometry with a larger GenECP basis."""
    atoms = moved(METHYL_IODIDE, 0.02)
    route = f"#P PBEPBE/GenECP Pseudo=Read EmpiricalDispersion=GD3BJ {GD3MBJ_IOPS} SP"
    return output(
        step(
            route,
            [atoms],
            -52.61,
            title="Step 1 - PBEPBE-GD3MBJ modQZ",
            body=basis_block(atoms, 1.7) + ecp_block(atoms),
        )
    )


def checkpoint_ts(dz: float) -> str:
    """A TS search and its frequency job that read the basis set from another job's checkpoint
    (ChkBasis in the first step), so the file names no basis set at all (D104)."""
    start = moved(METHYL_IODIDE, dz)
    end = moved(METHYL_IODIDE, dz + 0.01)
    pbe = "#P PBEPBE/ChkBasis Geom=Check Guess=Read EmpiricalDispersion=GD3BJ"
    return output(
        step(
            f"{pbe} Opt=(TS,CalcFC,NoEigenTest)",
            [start, end],
            -52.44,
            title="TS search from the pre-optimization's checkpoint",
            converged=True,
            terminate=False,
        ),
        step(
            f"{pbe.replace('Geom=Check', 'Geom=AllCheck')} Freq",
            [end],
            -52.44,
            title="Freq",
            frequencies=[-400.0, 60.0, 180.0, 540.0, 880.0, 1250.0, 1420.0, 2950.0, 3050.0],
            internal=True,
        ),
    )


def current_structure(atoms) -> list[str]:
    """The table Gaussian's default IRC integrator prints for each corrected point (D131)."""
    lines = [
        "                    CURRENT STRUCTURE",
        "                Cartesian Coordinates (Ang):                ",
        DASHES,
        " Center     Atomic                     Coordinates (Angstroms)",
        " Number     Number                        X           Y           Z",
        DASHES,
    ]
    for n, (_, number, x, y, z) in enumerate(atoms, start=1):
        lines.append(f" {n:6d} {number:10d} {x:19.6f} {y:11.6f} {z:11.6f}")
    lines.append(DASHES)
    return lines


def irc_point(direction: str, number: int, start: float = 0.0):
    """Methyl iodide with its carbon moved along z: 0.15 Å per point, up in the forward
    direction, down in the reverse; the TS (point 0) moved by `start`."""
    sign = 1 if direction == "forward" else -1
    return moved(METHYL_IODIDE, start + sign * 0.15 * number)


def irc_energy(number: int, ts_energy: float) -> float:
    return ts_energy - 0.0004 * number * number


def irc(
    directions=("forward",),
    points=4,
    *,
    style="lqa",
    checkpoint=True,
    ts_energy=-52.44,
    ending="minimum",
    start=0.0,
    first=1,
    max_points=10,
) -> str:
    """A Gaussian IRC in the layout Gaussian 16 prints (D131), modelled on real outputs.

    `directions` is one direction (`IRC=(Forward)` or `(Reverse)`) or both, run as one job
    whose paths are numbered 1 and 2. With `style` "lqa" a point's structure is the last input
    orientation before its "Point Number" line; with "hpc" (the default integrator) it is the
    CURRENT STRUCTURE printed after that line, while the input orientation before it is the
    predictor step. With `checkpoint` the TS is only the structure read from the checkpoint
    (Geom=Check), in another frame; otherwise it is printed as point 0. `ending` is "minimum",
    "max_points" or "stopped" (the file ends during the last path). `first` numbers the first
    point, as a restarted IRC continues from a later point."""
    both = len(directions) == 2
    which = "" if both else f"{directions[0].capitalize()},"
    integrator = "LQA," if style == "lqa" else ""
    route = (
        "#P PBEPBE/ChkBasis Geom=Check Guess=Read EmpiricalDispersion=GD3BJ "
        f"IRC=(RCFC,{which}{integrator}MaxPoints={max_points},StepSize=10)"
    )
    if not checkpoint:
        route = route.replace(" Geom=Check", "")
    ts = irc_point(directions[0], 0, start)
    body: list[str] = []
    if checkpoint:
        body += [' Structure from the checkpoint file:  "ts.chk"', " Charge =  0 Multiplicity = 1"]
        # Another frame, as a checkpoint's structure is: everything shifted along x.
        body += [f"  {el}{x + 3.0:30.12f}{y:20.12f}{z:20.12f}" for el, _, x, y, z in ts]
        body.append(" ")
    lines = [f" Maximum points per path      =  {max_points}"]
    if checkpoint:
        lines.append(f"   Energy From Chk =  {ts_energy:.7f}")
    else:
        lines += orientation(ts)
        lines.append(f" SCF Done:  E(RPBE-PBE) =  {ts_energy:.8f}     A.U. after   10 cycles")
    lines.append(" Point Number:   0          Path Number:   1")
    for path, direction in enumerate(directions, start=1):
        upper = direction.upper()
        for number in range(first, first + points):
            atoms = irc_point(direction, number, start)
            energy = irc_energy(number, ts_energy)
            lines.append(f" Point Number {number:2d} in {upper} path direction.")
            if style == "hpc":
                lines += orientation(moved(atoms, 0.02))  # the predictor step
                lines.append(
                    f" SCF Done:  E(RPBE-PBE) =  {energy + 0.0001:.8f}     A.U. after 9 cycles"
                )
                lines.append(f"   Corrected End Point Energy =  {energy:.6f}")
                lines.append(f" Point Number: {number:3d}          Path Number: {path:3d}")
                lines += current_structure(atoms)
            else:
                lines += orientation(atoms)
                lines.append(f" SCF Done:  E(RPBE-PBE) =  {energy:.8f}     A.U. after 9 cycles")
                lines.append(f" Point Number: {number:3d}          Path Number: {path:3d}")
            lines.append(f"   NET REACTION COORDINATE UP TO THIS POINT =  {0.1 * number:10.5f}")
        last = path == len(directions)
        if ending == "stopped" and last:
            return output(
                step(route, [], ts_energy, title="IRC", body=body + lines, terminate=False)
            )
        if ending == "max_points":
            lines.append(" Maximum number of steps reached.")
        else:
            lines.append(" PES minimum detected on this side of the pathway.")
        lines.append(f" Calculation of {upper} path complete.")
    lines += [
        " Reaction path calculation complete.",
        f" Energies reported relative to the TS energy of {ts_energy:16.6f}",
    ]
    return output(step(route, [], ts_energy, title="IRC", body=body + lines))


def end_point_opt_freq(
    direction: str, number: int, energy: float, imaginary: bool = False, further: int = 1
) -> str:
    """The optimization and frequency job of an IRC end point (D131): from the IRC's last point
    on to a structure `further` points of 0.15 Å beyond it."""
    first = irc_point(direction, number)
    last = irc_point(direction, number + further)
    pbe = "#P PBEPBE/ChkBasis Geom=Check Guess=Read EmpiricalDispersion=GD3BJ"
    frequencies = [60.0, 180.0, 540.0, 880.0, 1250.0, 1420.0, 2950.0, 3050.0, 3100.0]
    if imaginary:
        frequencies[0] = -60.0
    return output(
        step(
            f"{pbe} Opt", [first, last], energy, title="End point", converged=True, terminate=False
        ),
        step(
            f"{pbe.replace('Geom=Check', 'Geom=AllCheck')} Freq",
            [last],
            energy,
            title="Freq",
            frequencies=frequencies,
            internal=True,
        ),
    )


# ---------- a relaxed scan (D277) ----------


def scan_point_geometry(atoms, pair, distance):
    """`atoms` with the second atom of `pair` moved along the bond to `distance` Å."""
    i, j = (n - 1 for n in pair)
    a, b = atoms[i][2:], atoms[j][2:]
    length = math.dist(a, b)
    moved_to = tuple(a[k] + (b[k] - a[k]) * distance / length for k in range(3))
    return [(*atom[:2], *moved_to) if n == j else atom for n, atom in enumerate(atoms)]


def relaxed_scan_step(
    route, start, pair, step_size, energies, *, converged=None, jumps=(), terminate=True
) -> str:
    """One relaxed-scan step as Gaussian 16 prints it: for each scan point a first structure,
    then its optimized one with "Step number ... on scan point P out of Q" after each SCF and
    "Optimization completed." after the last; the summary when every point converged.
    `energies` holds each point's optimized SCF energy; `converged` (default all) the number of
    points that converged before the job stopped. A point in `jumps` also turns the first
    other atom by 0.6 Å, as a fall into another conformer does."""
    total = len(energies)
    done = total if converged is None else converged
    atoms0 = WATER if start is None else start
    first, second = pair
    lines = (
        step(
            route,
            [],
            terminate=False,
            body=[
                " The following ModRedundant input section has been read:",
                f" B {first} {second} S {total - 1} {step_size:.4f}",
                "",
            ],
        )
        .rstrip("\n")
        .splitlines()
    )
    base = math.dist(atoms0[first - 1][2:], atoms0[second - 1][2:])
    shifted = list(atoms0)
    for point in range(1, total + 1):
        atoms = scan_point_geometry(shifted, pair, base + (point - 1) * step_size)
        if point in jumps:
            other = next(n for n in range(len(atoms)) if n + 1 not in pair)
            name, number, x, y, z = atoms[other]
            shifted[other] = atoms[other] = (name, number, x + 0.6, y, z)
        energy = energies[point - 1]
        stopped = point > done
        for number, (structure, value) in enumerate(
            [(moved(atoms, 0.003), energy + 0.0004), (atoms, energy)], start=1
        ):
            lines += orientation(structure)
            lines.append(f" SCF Done:  E(RB3LYP) =  {value:.9f}     A.U. after   10 cycles")
            lines.append(
                f" Step number {number:3d} out of a maximum of  100 on scan point"
                f" {point:5d} out of {total:5d}"
            )
            if stopped:
                break
        if stopped:
            lines += [
                " Optimization stopped.",
                "    -- Number of steps exceeded,  NStep= 100",
                " Error termination via Lnk1e in /g16/l103.exe at Tue Nov 24 20:00:00 2026.",
            ]
            return "\n".join(lines) + "\n"
        lines += [" Optimization completed.", "    -- Stationary point found."]
    lines.append(" Summary of Optimized Potential Surface Scan (add -76.0 to energies):")
    for start_at in range(0, total, 5):
        chunk = energies[start_at : start_at + 5]
        lines.append(" " + "".join(f"{start_at + n + 1:>10d}" for n in range(len(chunk))))
        lines.append("     Eigenvalues --" + "".join(f"{e + 76.0:>10.5f}" for e in chunk))
    if terminate:
        lines.append(" Normal termination of Gaussian 16 at Tue Nov 24 20:00:00 2026.")
    return "\n".join(lines) + "\n"


def relaxed_scan(pair, step_size, energies, **options) -> str:
    """The four steps of a Saga node scan (D277a): SP, SP, stability and the relaxed scan."""
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    return output(
        step("#p HF/Gen SP", [WATER]),
        step(common + " SP", [WATER]),
        step(common + " Stable=(Opt,RRHF)", [WATER]),
        relaxed_scan_step(
            common + " Opt=(Tight,ModRedundant)", WATER, pair, step_size, energies, **options
        ),
    )


CHECKPOINT_FILES = {
    "TS_a_chk.out": lambda: checkpoint_ts(0.4),
    "TS_b_chk.out": lambda: checkpoint_ts(0.8),
}


CUSTOM_FILES = {
    "MeI_min.out": lambda: custom_chain(),
    "MeI_TS.out": lambda: custom_chain(ts=True),
    "MeI_TS_QZ.out": custom_single_point,
}


# D308: water's HF/STO-3G pre-optimization (from WATER moved 0.05 in z, its start geometry) and
# the B3LYP optimization with frequencies continuing it, which gives the node its geometry.
GEOMETRY_FILES = {
    "W_pre.log": lambda: output(
        step("#P HF/STO-3G Opt", [moved(WATER, 0.05), moved(WATER, 0.02)], -75.0, converged=True)
    ),
    "W_dft.log": lambda: opt_freq(moved(WATER, 0.02), WATER),
}


# D131: a TS with its IRC both ways (the reverse by the default integrator) and the job on
# the forward end point.
IRC_FILES = {
    "TS.out": lambda: checkpoint_ts(-0.01),
    "irc-forward.out": lambda: irc(points=6, ending="max_points"),
    "irc-reverse.out": lambda: irc(("reverse",), points=5, style="hpc"),
    "end-forward.out": lambda: end_point_opt_freq("forward", 6, -52.46),
}


if __name__ == "__main__":
    # `python -m tests.gaussian_text [--checkpoint | --irc | --geometry] <folder>`
    files = {
        "--checkpoint": CHECKPOINT_FILES,
        "--irc": IRC_FILES,
        "--geometry": GEOMETRY_FILES,
    }.get(sys.argv[1], CUSTOM_FILES)
    folder = Path(sys.argv[-1])
    folder.mkdir(parents=True, exist_ok=True)
    for name, make in files.items():
        (folder / name).write_text(make(), encoding="utf-8")
