"""ORCA output parser (FR-IMP-06, docs/spec/05 §3; D64).

Written by hand like the Gaussian parser (D61) rather than with cclib: cclib does not read
the input keywords, the solvation model or the thermochemistry summary, and it merges an
`opt freq` job into one record.

The level of theory comes from the `!` keyword lines of the input that ORCA echoes at the top
of the output, and the solvation model from the CPCM block it prints. An `opt freq` job
becomes two steps (the optimization, then the frequency job on its final geometry), the way
Gaussian runs a compound route. Only real (not translation or rotation) modes are kept as
frequencies, imaginary ones negative as ORCA prints them.

An IRC (D133) prints only its energies; ORCA writes the points to `<base>_IRC_F_trj.xyz` and
`<base>_IRC_B_trj.xyz` beside the output, named in the output, which `parse` reads through
`companion` when it is given one (the folder the file was picked in, or its stored copy's).
"""

import contextlib
import re
from collections.abc import Callable
from dataclasses import replace

from chembook3d.parsers.common import (
    FREQUENCY_SCALE,
    G_MODEL,
    S2,
    S2_IDEAL,
    SPIN_KEYS,
    Criterion,
    IrcPoint,
    IrcRun,
    ParsedFile,
    ParsedStep,
    Route,
    add_constraint,
    coordinate_name,
    is_atom,
    set_thermo_model,
)
from chembook3d.xyz import Atom, element_of

PROGRAM = "ORCA"

# cm⁻¹ → GHz, and cm⁻¹ → K (h·c/k), for rotational constants and temperatures (CODATA 2018).
GHZ_PER_WAVENUMBER = 29.9792458
KELVIN_PER_WAVENUMBER = 1.438776877


OPTIMIZATIONS = ("optimization", "ts_optimization")  # the job types that move the structure


class NotOrcaOutput(ValueError):
    pass


# ---------- keywords ----------

OPT_KEYWORDS = {
    "OPT", "COPT", "ZOPT", "GDIIS-OPT", "TIGHTOPT", "VERYTIGHTOPT", "LOOSEOPT", "NORMALOPT",
    "CRUDEOPT", "SLOPPYOPT", "L-OPT",
}  # fmt: skip
TS_KEYWORDS = {"OPTTS", "SCANTS"}
FREQ_KEYWORDS = {"FREQ", "NUMFREQ", "ANFREQ"}
SINGLE_POINT_KEYWORDS = {"SP", "ENGRAD", "NUMGRAD"}
OTHER_JOB_KEYWORDS = {"MD", "IRC", "NEB", "NEB-TS", "NEB-CI", "ZOOM-NEB", "GOAT", "NMR", "EPR"}
JOB_KEYWORDS = (
    OPT_KEYWORDS | TS_KEYWORDS | FREQ_KEYWORDS | SINGLE_POINT_KEYWORDS | OTHER_JOB_KEYWORDS
)
REFERENCES = {"RHF": "R", "UHF": "U", "ROHF": "RO", "RKS": "R", "UKS": "U", "ROKS": "RO"}
# Keywords that set accuracy, approximations, printing or resources: not part of the level.
SETTINGS = set(
    """
    ALLPOP ANGS AUTOAUX AUTOSTART AUTOTRAH BOHRS CHELPG CONV COSX DAMP DECONTRACT DEFGRID1
    DEFGRID2 DEFGRID3 DIRECT EXTREMESCF FROZENCORE HCORE HIRSHFELD HUECKEL KDIIS KEEPDENS
    KEEPINTS LARGEPRINT LOOSEPNO LOOSESCF LSHIFT MBIS MINIPRINT MOREAD NBO NOAUTOSTART
    NOCOSX NODAMP NOFINALGRID NOFROZENCORE NOITER NOLSHIFT NOPOP NOPRINTMOS NORI NORMALPNO
    NORMALPRINT NORMALSCF NOSOSCF NOSPLIT-RI-J NOSYM NOTRAH NOUSESYM PATOM PDBFILE PMODEL
    PRINTBASIS PRINTMOS READINTS RI RIJCOSX RIJDX RIJK RIJONX SCANTS SCFCONV10 SCFCONV6
    SCFCONV7 SCFCONV8 SCFCONV9 SEMIDIRECT SLOPPYSCF SLOWCONV SMALLPRINT SOSCF SPLIT-RI-J
    STRONGSCF TIGHTPNO TIGHTSCF TRAH UCO UNO USESYM VERYSLOWCONV VERYTIGHTSCF XYZFILE
    """.split()
)
# D327: more of them, by the names ORCA 6's own input library (orca-pi) and its manual give.
SETTINGS |= set(
    """
    3CONV ADIIS AIM ALLOWRHF AODIIS AODIISTRAH BPOP CALCGUESSENERGY CDOUBLE CFLOAT CHEAPINTS
    CHELPG(LARGE) CLUSTERALL COSJXC COSXCLUSTERALL DENSITYANALYSIS DIIS DIISTRAH DOEQ DOUBLE
    EHTANO ENERGY EXTRATIGHTSCF FLOAT FMM FMOPOP FRACOCC FREEZEANDRELEASE FRSOSCF GRIDPRINT
    KDIISTRAH KEEPDENSITY KEEPFOCK KEEPRESPDENSITY KEEPTRANSDENSITY LEAN2AH LEANSCFSTART LIBINT
    LOEWDIN MASS2016 MAYER MODIIS MULLIKEN NOADIIS NOAIM NOALLOWRHF NOAODIIS NOBUPO NOCHEAPINTS
    NODIIS NOEQ NOFMOPOP NOFRACOCC NOHIRSHFELD NOINCREMENTAL NOKDIIS NOKEEPDENS NOKEEPDENSITY
    NOKEEPFOCK NOKEEPINTS NOLIBINT NOLOEWDIN NOMAYER NOMBIS NOMODIIS NOMOPRINT NOMULLIKEN NONBO
    NONPA NOPROP NOPROPFILE NOREADINTS NOREDUCEDPOP NORIJCOSX NORIJONX NOSCFSTAB NOSHARK
    NOSLOPPYSCFCHECK NOSMARTSCF NOSMEAR NOSPLITRIJ NOSPLITRIJK NOSYMMETRY NOTRAHRANDOMIZE NOUCO
    NOUNO NOUSESHARK NOUSESYMMETRY NOXCFUN NPA PAF PMODELX PMODELXAV PMODELXPM POPDISP PREFERC2V
    PREFERD2 PRINTGAP PRINTTHERMOCHEM PROPERTIESONLY REDUCEDPOP REFGRID RESCUE RESP RI-JK RIAO
    RICOSJ RICOSJX RIJXC ROTINVGRID SCALEPC SCFCHECKGRAD SCFCONVFORCED SCFLBFGS SCFLBOFILL
    SCFLPOWELL SCFLSR1 SCFSOLVERTIME SCFSTAB SCFSTABILITY SHARK SLOPPYSCFCHECK SMARTSCF SMEAR
    SPLITRIJ STAB STABILITY SYMBREAKGUESS UCDOUBLE UCFLOAT USEC2V USED2 USEGRAMSCHMIDT
    USEINCREMENTAL USESHARK USESYMMETRY WRITEONLYINITIALPROPFILE XCFUN
    AMFI NOSOCENERGY REL1C RELDLU RELFULL SOCENERGY SOMF ZEFF-SOC VEFF-SOC
    """.split()
)
# D327: scalar relativistic Hamiltonians. The energies of two of them, or of one and none,
# are not comparable, so the Hamiltonian is part of the level. `/RI` only approximates its
# integrals, and DKH alone is second order.
_RELATIVISTIC = re.compile(r"^(ZORA|IORA|IORAMM|DKH[12]?|(?:DLU-)?X2C|NESC)(?:[/_]RI)?$")
_REL_BLOCK = re.compile(r"^%rel\b")
_DISPERSION = re.compile(r"^(D2|D3|D3BJ|D3ZERO|D3TZ|D4|NL|SCNL|ABC)$")
_SOLVATION = re.compile(r"^(CPCM|CPCMC|SMD|ALPB|DDCOSMO|COSMORS)(?:\((.*)\))?$")
_BASIS = re.compile(
    r"^((MA-|DKH-|ZORA-|X2C-)?(DEF2|DEF)-.*|(AUG-|MAUG-|JUN-|JUL-|MAY-|APR-)?CC-P.*|"
    r"\d-\d+\+*G.*|STO-\dG|SV|SVP|SV\(P\)|TZV|TZVP|TZVPP|QZVP|QZVPP|(AUG-)?PC(SEG|SSEG|J)?-\d|"
    r"X2C-.*|ANO-.*|SARC-.*|SARC2-.*|LANL.*|EPR-.*|IGLO-.*|MINI|MINIS|MIDI|MINIX|6-31.*|"
    r"(OLD-|DKH-|ZORA-)?(SV|TZV|QZV).*|W1-.*|PCSEG-\d|CC-PWCV.*)$"
)
# Methods that carry their own basis set (composite "3c" methods and semi-empirical xTB).
_BUILT_IN_BASIS = re.compile(r"(-3C$|^XTB\d?$|^GFN\d?-XTB$|^GFN-FF$|^NATIVE-GFN)")
_PAL = re.compile(r"^PAL\d+$")
_GRID = re.compile(r"^(FINAL)?GRID\d+$|^DEFGRID\d$|^SCFCONV\d+$|^SMARTSCF\(|^(RI-)?SOMF\(")
# D327: functionals written with a slash; any other word with one is an auxiliary basis set.
_METHODS_WITH_SLASH = {"B3LYP/G"}


def has_built_in_basis(method: str) -> bool:
    return bool(_BUILT_IN_BASIS.search(method.upper()))


def _is_auxiliary(word: str) -> bool:
    """RI/COSX auxiliary basis sets (def2/J, def2-TZVP/C, AutoAux) do not change the level."""
    return ("/" in word and word not in _METHODS_WITH_SLASH) or word.startswith("AUTOAUX")


def _is_setting(word: str) -> bool:
    """Accuracy, approximations, printing and resources, which do not change the level."""
    return bool(word in SETTINGS or _PAL.match(word) or _GRID.match(word))


def _hamiltonian(word: str) -> str | None:
    """D327: `ZORA`, `ZORA/RI` → "ZORA", `DKH` → "DKH2"; None for any other word."""
    match = _RELATIVISTIC.match(word.upper())
    if match is None:
        return None
    return "DKH2" if match.group(1) == "DKH" else match.group(1)


def relativistic_block(echoed: list[str]) -> str | None:
    """D327: the Hamiltonian a `%rel` block asks for (`method ZORA`, `method DKH order 1`), ""
    for `method none`, None when the input (its lines, lower case) sets none there."""
    words: list[str] = []
    inside = False
    for line in echoed:
        if _REL_BLOCK.match(line):
            inside, line = True, line[len("%rel") :]
        if inside:
            found = line.split("#", 1)[0].replace("=", " ").split()
            words += found
            inside = "end" not in found
    values = dict(zip(words, words[1:], strict=False))
    method = values.get("method", "").strip("\"'")
    if not method:
        return None
    named = _hamiltonian(method)
    if named is None:
        return ""  # none
    if named == "DKH2" and values.get("order") == "1":
        return "DKH1"
    return "DLU-X2C" if named == "X2C" and values.get("dlu") == "true" else named


def parse_keywords(
    words: list[str], multiplicity: int | None, echoed: list[str] | None = None
) -> Route:
    """The level and job type from ORCA's `!` keywords (case-insensitive), and D327 the
    Hamiltonian of a `%rel` block in the `echoed` input, which overrides the keywords'."""
    route = Route(text="! " + " ".join(words))
    keywords = [word.upper() for word in words]
    route.job_type = _job_type(keywords)
    if route.job_type in OPTIMIZATIONS:
        route.compound_freq = not FREQ_KEYWORDS.isdisjoint(keywords)

    for keyword in keywords:
        _read_level_keyword(keyword, route)
    route.method = _with_reference(route.method, keywords, multiplicity)
    hamiltonian = _requested_hamiltonian(keywords, echoed or [])
    if route.method and hamiltonian:
        route.method = f"{hamiltonian}-{route.method}"  # D327: ZORA-PBE0, ZORA-UPBE0
    return route


def _job_type(keywords: list[str]) -> str:
    asked = set(keywords)
    if asked & OTHER_JOB_KEYWORDS:
        return "other"
    if asked & TS_KEYWORDS:
        return "ts_optimization"
    if asked & OPT_KEYWORDS:
        return "optimization"
    if asked & FREQ_KEYWORDS:
        return "frequency"
    return "single_point"


def _read_level_keyword(keyword: str, route: Route) -> None:
    """Puts one keyword's dispersion, solvation, basis set or method in the route. The method is
    the first word that is nothing else ORCA knows."""
    if keyword in JOB_KEYWORDS or keyword in REFERENCES or _hamiltonian(keyword):
        return  # read by `_job_type`, `_with_reference` and `_requested_hamiltonian`
    if _DISPERSION.match(keyword):
        route.dispersion = keyword
    elif match := _SOLVATION.match(keyword):
        route.solvation_model = match.group(1)
        if match.group(2):
            route.solvent = match.group(2).strip().strip('"').lower()
    elif _is_auxiliary(keyword) or _is_setting(keyword):
        pass  # not part of the level; def2/J would else be taken for a basis set
    elif _BASIS.match(keyword):
        route.basis = route.basis or keyword
    elif route.method is None:
        route.method = keyword


def _with_reference(
    method: str | None, keywords: list[str], multiplicity: int | None
) -> str | None:
    """The method with the prefix of the reference the keywords name last (`UKS PBE0` for a
    singlet → "UPBE0"). `! UHF` with no other method is Hartree-Fock itself."""
    reference = next((word for word in reversed(keywords) if word in REFERENCES), None)
    if reference is None:
        return method
    if method is None and reference.endswith("HF"):
        method = "HF"
    if not method:
        return method
    # A12, as for Gaussian: the default reference (restricted for singlets, unrestricted
    # otherwise) is not written; RO and a non-default choice are.
    prefix = REFERENCES[reference]
    default = None
    if multiplicity:
        default = "R" if multiplicity == 1 else "U"
    return method if prefix == default else prefix + method


def _requested_hamiltonian(keywords: list[str], echoed: list[str]) -> str | None:
    """D327: the scalar relativistic Hamiltonian of the job, from the input's `%rel` block, else
    from the last keyword that names one; None or "" for a non-relativistic job."""
    in_block = relativistic_block(echoed)
    if in_block is not None:
        return in_block
    named = [found for word in keywords if (found := _hamiltonian(word))]
    if not named:
        return None
    return "DLU-X2C" if named[-1] == "X2C" and "RELDLU" in keywords else named[-1]


# ---------- output sections ----------

_FLOAT = r"[-+]?\d+\.\d*(?:[Ee][-+]?\d+)?"
_ECHO = re.compile(r"^\|\s*\d+>\s?(.*)$")
_THERMO = {
    "electronic": re.compile(r"^Electronic energy\s+\.\.\.\s+(" + _FLOAT + ")"),
    "zpe": re.compile(r"^Zero point energy\s+\.\.\.\s+(" + _FLOAT + ")"),
    "e_thermal": re.compile(r"^Total thermal energy\s+(?:\.\.\.\s+)?(" + _FLOAT + ")"),
    "e_corr": re.compile(r"^Total correction\s+(" + _FLOAT + ")"),
    "h": re.compile(r"^Total Enthalpy\s+\.\.\.\s+(" + _FLOAT + ")"),
    "g": re.compile(r"^Final Gibbs free energy\s+\.\.\.\s+(" + _FLOAT + ")"),
    "g_corr": re.compile(r"^G-E\(el\)\s+\.\.\.\s+(" + _FLOAT + ")"),
    "temperature": re.compile(r"^Temperature\s+\.\.\.\s+(" + _FLOAT + ") K"),
    "pressure": re.compile(r"^Pressure\s+\.\.\.\s+(" + _FLOAT + ") atm"),
    "molecular_mass": re.compile(r"^Total Mass\s+\.\.\.\s+(" + _FLOAT + ") AMU"),
}
_POINT_GROUP = re.compile(r"^Point Group:\s+(\S+),\s+Symmetry Number:\s+(\d+)")
_ROTATIONAL = re.compile(r"^Rotational constants in cm-1:\s+(.*)$")
# D162: the "UHF SPIN CONTAMINATION" block printed after an unrestricted SCF.
_S2 = re.compile(r"^Expectation value of <S\*\*2>\s*:\s*(-?\d+\.\d+)")
_S2_IDEAL = re.compile(r"^Ideal value S\*\(S\+1\) for S=\S+\s*:\s*(-?\d+\.\d+)")
_LINEAR_GROUPS = {"DINFH": "D*H", "CINFV": "C*V"}
_FREQUENCY = re.compile(r"^\s*(\d+):\s+(" + _FLOAT + r")\s+cm\*\*-1")
_SCAN_STEP = re.compile(r"RELAXED SURFACE SCAN STEP\s+(\d+)")
# D163: ORCA prints its frequencies already scaled by this factor (`%freq ScalFreq`), and says
# whether its entropy is Grimme's quasi-RRHO.
_SCALING = re.compile(r"^Scaling factor for frequencies =\s+(\d*\.?\d+)")
_QUASI_RRHO = re.compile(r"^Quasi RRHO\s+\.\.\.\s+(True|False)", re.IGNORECASE)
_SCALFREQ = re.compile(r"\bscalfreq\s*=?\s*(\d*\.?\d+)")
_COORDINATES = "CARTESIAN COORDINATES (ANGSTROEM)"  # the title of each structure's table
_ENERGY = "FINAL SINGLE POINT ENERGY"


def looks_like_orca(text: str) -> bool:
    head = text[:20000]
    return "* O   R   C   A *" in head or ("Program Version" in head and "ORCA" in head)


def _read_input(lines: list[str]) -> tuple[list[str], list[str]]:
    """The echoed input: its `!` keywords, and all its lines (lower case) for blocks."""
    words: list[str] = []
    echoed: list[str] = []
    for line in lines[:3000]:
        match = _ECHO.match(line)
        if not match:
            if echoed and "****END OF INPUT****" in line:
                break
            continue
        text = match.group(1)
        if "****END OF INPUT****" in text:
            break
        echoed.append(text.strip().lower())
        stripped = text.strip()
        if stripped.lower().startswith("$new_job"):
            break  # only the first job is read (A18)
        if stripped.startswith("!"):
            words += stripped[1:].split("#", 1)[0].split()
    return words, echoed


# D123b: the rows of the "Geometry convergence" table printed after each optimization cycle.
_CRITERION = re.compile(
    r"^\s+(Energy change|RMS gradient|MAX gradient|RMS step|MAX step)"
    r"\s+(\S+)\s+(\S+)\s+(YES|NO)\s*$"
)
_CRITERION_UNITS = {"change": "Eh", "gradient": "Eh/bohr", "step": "bohr"}


def _criterion(match: re.Match) -> Criterion | None:
    """The row of the convergence table that `_CRITERION` matched; None when a value in it is
    not a number."""
    try:
        value, threshold = float(match.group(2)), float(match.group(3))
    except ValueError:
        return None
    name = match.group(1).replace("MAX", "Maximum")
    unit = _CRITERION_UNITS[name.split()[-1]]
    return Criterion(name, value, threshold, match.group(4) == "YES", unit)


def _read_coordinates(lines: list[str], start: int) -> tuple[list[Atom], int]:
    """The atoms of the coordinate table whose title is at lines[start] (dashes follow it, then
    one atom a line), and the index of the line after them."""
    atoms = []
    i = start + 2
    while i < len(lines):
        words = lines[i].split()
        if len(words) != 4:
            break
        element = element_of(words[0])
        if element is None:
            break
        atoms.append(Atom(element, *(float(value) for value in words[1:])))
        i += 1
    return atoms, i


def _read_normal_modes(
    lines: list[str], start: int, atom_count: int
) -> tuple[list[list[list[float]]], int]:
    """The whole modes ([mode][atom][xyz]) of the NORMAL MODES table that starts at
    lines[start], and the index of the line that ends it. The table is printed in blocks of up
    to six (or ten) modes: their numbers, then one row for x, y and z of each atom."""
    columns: dict[int, list[float]] = {}  # mode number: its displacements, x, y, z per atom
    row_count = 3 * atom_count
    i = start
    while i < len(lines):
        line = lines[i]
        if line.startswith(("The first frequency", "-----------")):
            break
        i += 1
        words = line.split()
        if words and all(word.isdigit() for word in words) and row_count:
            mode_numbers = [int(word) for word in words]
            if i < len(lines) and lines[i].split()[0:1] != ["0"]:
                i += 1  # the irrep row printed with UseSym
            _read_mode_rows(lines[i : i + row_count], mode_numbers, columns)
            i += row_count
    modes = [
        [columns[number][3 * atom : 3 * atom + 3] for atom in range(atom_count)]
        for number in sorted(columns)
        if len(columns[number]) == row_count
    ]
    return modes, i


def _read_mode_rows(
    rows: list[str], mode_numbers: list[int], columns: dict[int, list[float]]
) -> None:
    """Adds the rows of one block of the NORMAL MODES table to its modes' columns."""
    for row in rows:
        try:
            values = [float(value) for value in row.split()[1:]]
        except ValueError:  # a file cut off inside a number: the table ends here
            return
        for number, value in zip(mode_numbers, values, strict=False):
            columns.setdefault(number, []).append(value)


def _version(lines: list[str]) -> str | None:
    for line in lines[:300]:
        if match := re.search(r"Program Version\s+(\S+)", line):
            return match.group(1)
    return None


def _printed_multiplicity(lines: list[str]) -> int | None:
    for line in lines:
        if _is_scf_setting(line, "Multiplicity"):
            return int(line.split()[-1])
    return None


def _is_scf_setting(line: str, name: str) -> bool:
    """A line of the SCF settings, such as ` Total Charge           Charge          ....    0`."""
    return line.startswith(f" {name}") and "...." in line


def _termination(lines: list[str]) -> str:
    tail = lines[-200:]
    return "normal" if any("ORCA TERMINATED NORMALLY" in line for line in tail) else "abnormal"


def _add_structure(
    step: ParsedStep, atoms: list[Atom], energy: float | None = None, point: int | None = None
) -> int:
    """Adds a structure to the step, with its energy and scan point; returns its index."""
    step.geometries.append(atoms)
    step.geometry_energies.append(energy)
    step.geometry_points.append(point)
    return len(step.geometries) - 1


class _StepReader:
    """Reads one job step of an output into `step`, line by line, as Gaussian's reader does.

    `read` shows each line to the `_read_…` methods in the order of `_LINE_READERS`; the first
    one that knows the line keeps what it says and returns True. A method that reads a whole
    table moves `self.next_line` past it. ORCA prints a structure first and then its energy and
    its convergence, so those belong to the last structure read. When the lines run out, the
    `_settle_…` methods decide which structures, frequencies and energies are the step's."""

    def __init__(self, lines: list[str], step: ParsedStep):
        self.lines = lines
        self.next_line = 0
        self.step = step
        self.scan_point: int | None = None  # D101: the relaxed scan step being read
        self.final_evaluation = False  # the next structure is the converged one, printed again
        # The frequencies as printed, (number, cm⁻¹), translations and rotations included; the
        # number of the first one ORCA counts as a vibration; and a mode for each of them.
        self.frequencies: list[tuple[int, float]] = []
        self.first_vibration: int | None = None
        self.modes: list[list[list[float]]] = []
        self.rotational_constants: list[float] | None = None  # cm⁻¹

    def read(self) -> None:
        while self.next_line < len(self.lines):
            line = self.lines[self.next_line]
            self.next_line += 1
            for read_line in self._LINE_READERS:
                if read_line(self, line):
                    break

        self._settle_structures()
        self._settle_frequencies()
        self._settle_rotation()
        self._settle_thermochemistry()

    # ---------- one line at a time ----------

    @property
    def _this_line(self) -> int:
        """The index of the line being read; `next_line` is already past it."""
        return self.next_line - 1

    def _read_structure(self, line: str) -> bool:
        if line.strip() != _COORDINATES:
            return False
        atoms, self.next_line = _read_coordinates(self.lines, self._this_line)
        if atoms:
            structure = _add_structure(self.step, atoms, point=self.scan_point)
            self.step.geometry_criteria.append([])
            if self.final_evaluation and self.step.converged_geometries:
                self.step.converged_geometries[-1] = structure
            self.final_evaluation = False
        return True

    def _read_energy(self, line: str) -> bool:
        if not line.startswith(_ENERGY):
            return False
        with contextlib.suppress(IndexError, ValueError):  # a line cut off before its number
            self.step.scf_energy = float(line.split()[4])
            if self.step.geometry_energies:
                self.step.geometry_energies[-1] = self.step.scf_energy
        return True

    def _read_spin(self, line: str) -> bool:
        """D162: the last SCF's values count, as its energy does."""
        if match := _S2.match(line):
            self.step.printed[S2] = match.group(1)
        elif match := _S2_IDEAL.match(line):
            self.step.printed[S2_IDEAL] = match.group(1)
        else:
            return False
        return True

    def _read_optimization(self, line: str) -> bool:
        """How the optimization goes: its convergence table after each cycle, and its end."""
        step = self.step
        if match := _CRITERION.match(line):
            # The table belongs to the cycle's structure, the last one read.
            criterion = _criterion(match)
            if criterion is not None and step.geometry_criteria:
                step.geometry_criteria[-1].append(criterion)
        elif "THE OPTIMIZATION HAS CONVERGED" in line:
            step.optimization_converged = True
            if step.geometries:
                step.converged_geometries.append(len(step.geometries) - 1)
        elif "The optimization did not converge" in line:
            step.optimization_converged = False
        elif "FINAL ENERGY EVALUATION AT THE STATIONARY POINT" in line:
            self.final_evaluation = True
        else:
            return False
        return True

    def _read_scan_progress(self, line: str) -> bool:
        if match := _SCAN_STEP.search(line):
            self.step.scan = "relaxed"
            self.scan_point = int(match.group(1))
        elif line.strip() == "* Parameter Scan Calculation *":
            self.step.scan = "rigid"
        else:
            return False
        return True

    def _read_charge(self, line: str) -> bool:
        if self.step.charge is None and _is_scf_setting(line, "Total Charge"):
            self.step.charge = int(line.split()[-1])
        elif self.step.multiplicity is None and _is_scf_setting(line, "Multiplicity"):
            self.step.multiplicity = int(line.split()[-1])
        else:
            return False
        return True

    def _read_vibrations(self, line: str) -> bool:
        """The first table of frequencies and the first of normal modes; later ones repeat
        them."""
        title = line.strip()
        if title == "VIBRATIONAL FREQUENCIES" and not self.frequencies:
            self._read_frequency_table()
        elif title == "NORMAL MODES" and not self.modes:
            atom_count = len(self.frequencies) // 3
            if self.step.geometries:
                atom_count = len(self.step.geometries[-1])
            self.modes, self.next_line = _read_normal_modes(
                self.lines, self._this_line + 2, atom_count
            )
        elif line.startswith("The first frequency considered to be a vibration is"):
            self.first_vibration = int(line.split()[-1])
        else:
            return False
        return True

    def _read_frequency_table(self) -> None:
        """Reads on from the title of the frequency table, first through the few lines before
        its first row, one of which gives the scale factor, then through its rows."""
        last_header_line = min(self._this_line + 20, len(self.lines))
        while self.next_line < last_header_line:
            line = self.lines[self.next_line]
            if _FREQUENCY.match(line):
                break
            if match := _SCALING.match(line):
                self.step.printed[FREQUENCY_SCALE] = match.group(1)  # D163: "(already applied!)"
            self.next_line += 1
        while self.next_line < len(self.lines):
            match = _FREQUENCY.match(self.lines[self.next_line])
            if match is None:
                break
            self.frequencies.append((int(match.group(1)), float(match.group(2))))
            self.next_line += 1

    def _read_entropy_model(self, line: str) -> bool:
        """D163: whether the printed G is quasi-RRHO, by ORCA's own setting where it prints it,
        else by the heading of its entropy."""
        if match := _QUASI_RRHO.match(line):
            quasi = match.group(1).lower() == "true"
            self.step.printed[G_MODEL] = "qRRHO" if quasi else "RRHO"
        elif line.startswith("Vibrational entropy computed according to the QRRHO"):
            self.step.printed.setdefault(G_MODEL, "qRRHO")
        else:
            return False
        return True

    def _read_rotation(self, line: str) -> bool:
        """What the rigid-rotor part of the thermochemistry is computed from, as first
        printed."""
        step = self.step
        if (match := _POINT_GROUP.match(line)) and "symmetry_number" not in step.thermo:
            group = match.group(1)
            step.thermo["point_group"] = _LINEAR_GROUPS.get(group.upper(), group)
            step.thermo["symmetry_number"] = int(match.group(2))
            step.printed["symmetry"] = line.strip()
        elif (match := _ROTATIONAL.match(line)) and self.rotational_constants is None:
            with contextlib.suppress(ValueError):
                constants = [float(value) for value in match.group(1).split()]
                if len(constants) == 3:
                    self.rotational_constants = constants
        else:
            return False
        return True

    def _read_thermochemistry(self, line: str) -> bool:
        for key, pattern in _THERMO.items():
            if key not in self.step.thermo and (match := pattern.match(line)):
                self.step.thermo[key] = float(match.group(1))
                self.step.printed[key] = line.strip()
                return True
        return False

    _LINE_READERS = (
        _read_structure,
        _read_energy,
        _read_spin,
        _read_optimization,
        _read_scan_progress,
        _read_charge,
        _read_vibrations,
        _read_entropy_model,
        _read_rotation,
        _read_thermochemistry,
    )

    # ---------- when every line has been read ----------

    def _settle_structures(self) -> None:
        step = self.step
        if not any(step.geometry_criteria):
            step.geometry_criteria = []
        if step.scan == "rigid":  # every structure of a rigid scan is one of its points
            step.geometry_points = list(range(1, len(step.geometries) + 1))
            step.converged_geometries = list(range(len(step.geometries)))

    def _settle_frequencies(self) -> None:
        """Keeps the frequencies and modes that are vibrations.

        D325: frequencies inside an optimization are a Hessian computed on the way (Calc_Hess,
        Recalc_Hess), not the final structure's, so the step keeps none, nor their
        thermochemistry. `! Opt Freq`'s own are on its frequency step."""
        step = self.step
        if not self.frequencies:
            return
        if step.job_type in OPTIMIZATIONS:
            step.thermo = {}
            step.printed = {key: step.printed[key] for key in step.printed if key in SPIN_KEYS}
            return
        first = self.first_vibration
        if first is None:  # after 3 translations and 3 rotations, 2 for a linear molecule
            first = 5 if self._has_linear_group() else 6
        step.frequencies = [value for number, value in self.frequencies if number >= first]
        if len(self.modes) == len(self.frequencies):
            step.normal_modes = self.modes[first:]

    def _has_linear_group(self) -> bool:
        return self.step.thermo.get("point_group") in _LINEAR_GROUPS.values()

    def _settle_rotation(self) -> None:
        """Keeps the rotational constants (GHz) and temperatures (K) of a step with frequencies.
        A linear molecule does not rotate about its axis: that constant is printed as 0 and has
        no temperature."""
        constants = self.rotational_constants
        if constants is None or not self.step.frequencies:
            return
        self.step.thermo["rotational_constants"] = [
            constant * GHZ_PER_WAVENUMBER for constant in constants
        ]
        self.step.thermo["rotational_temperatures"] = [
            constant * KELVIN_PER_WAVENUMBER for constant in constants if constant != 0.0
        ]

    def _settle_thermochemistry(self) -> None:
        """Adds the two sums ORCA does not print, from the electronic energy it repeats in its
        thermochemistry; a step without another energy takes that one."""
        step, thermo = self.step, self.step.thermo
        electronic = thermo.pop("electronic", None)
        if electronic is None:
            return
        step.printed.pop("electronic", None)
        if "zpe" in thermo:
            thermo["e_zpe"] = electronic + thermo["zpe"]
        if "h" in thermo:
            thermo["h_corr"] = thermo["h"] - electronic
        if step.scf_energy is None:
            step.scf_energy = electronic


# ---------- IRC (D133) ----------

IRC_HEADER = "Intrinsic Reaction Coordinate Calculation"
_IRC_REQUESTED = re.compile(r"^Direction\s+\.\.\.\.\s+(.*?)\s*$")
_IRC_MAX_ITER = re.compile(r"^Max\. no of cycles\s+MaxIter\s+\.\.\.\.\s+(\d+)")
_IRC_STORED = re.compile(r"^Storing (forward|backward) trajectory in\s+\.\.\.\.\s+(\S+)")
_IRC_BLOCK = re.compile(r"^\s*\*\s+(FORWARD|BACKWARD) IRC\s+\*\s*$")
_IRC_ITERATION = re.compile(r"^\s*(\d+)\s+(" + _FLOAT + r")\s+" + _FLOAT + r"\s+" + _FLOAT)
_IRC_TS_SUMMARY = re.compile(r"^\s*\d+\s+(" + _FLOAT + r")\s+.*<= TS\s*$")
_IRC_SIDES = {"forward": "forward", "backward": "reverse"}
_XYZ_ENERGY = re.compile(r"\bE\s+(" + _FLOAT + ")")

# Reads a file ORCA wrote beside the output, by the name the output gives it; None if absent.
Companion = Callable[[str], bytes | None]


def irc_trajectories(text: str) -> list[str]:
    """D134: the names of the trajectories an ORCA IRC output says it wrote beside itself."""
    if IRC_HEADER not in text:
        return []
    return [match.group(2) for line in text.splitlines() if (match := _IRC_STORED.match(line))]


def _trajectory(text: str) -> list[tuple[list[Atom], float | None]]:
    """The whole structures of an ORCA trajectory, each with the energy on its comment line."""
    lines = text.lstrip("\ufeff").splitlines()
    frames: list[tuple[list[Atom], float | None]] = []
    i = 0
    while i < len(lines):
        header = lines[i].strip()
        if not header:
            i += 1
            continue
        if not header.isdigit() or i + 1 >= len(lines):
            break
        count = int(header)
        match = _XYZ_ENERGY.search(lines[i + 1])
        atoms = []
        for line in lines[i + 2 : i + 2 + count]:
            parts = line.split()
            element = element_of(parts[0]) if len(parts) == 4 else None
            if element is None:
                break
            try:
                atoms.append(Atom(element, *(float(v) for v in parts[1:])))
            except ValueError:
                break
        if len(atoms) != count:
            break  # the file ends inside a structure
        frames.append((atoms, float(match.group(1)) if match else None))
        i += 2 + count
    return frames


def _read_irc(lines: list[str], step: ParsedStep, companion: Companion | None) -> None:
    """D133: an IRC's directions, endings and TS from the output, its points from the
    trajectories beside it. The step's structures become the TS (the last structure before the
    IRC) and then each direction's points, as Gaussian's IRC reader leaves them; a trajectory
    that is not there leaves its direction without points, named in `IrcRun.missing`."""
    header = next((n for n, line in enumerate(lines) if IRC_HEADER in line), None)
    if header is None:
        return
    run = IrcRun(requested="both")
    ts, run.ts_energy = _last_structure(lines[:header])
    trajectories, iterations = _read_irc_report(lines[header:], run)
    if not run.directions:
        run.directions = {1: run.requested}
        if run.requested == "both":
            run.directions = {1: "forward", 2: "reverse"}

    step.geometries, step.geometry_energies, step.geometry_points = [], [], []
    step.geometry_criteria, step.converged_geometries = [], []
    if ts:
        structure = _add_structure(step, ts, run.ts_energy)
        run.points.append(IrcPoint(1, 0, structure, run.ts_energy, 0.0))
        step.node_geometry = 0  # the job's structure is the TS, as before the IRC was read
    for path, direction in sorted(run.directions.items()):
        run.endings.setdefault(
            path, _irc_ending(iterations.get(path), run.max_points, step.termination)
        )
        name = trajectories.get(direction)
        contents = companion(name) if companion and name else None
        if name is None or contents is None:
            run.missing.append(name or f"the {direction} trajectory")
            continue
        run.files[name] = contents
        _add_irc_points(contents, path, run, step, ts)
    step.converged_geometries = sorted({point.structure for point in run.points})
    step.irc = run


def _last_structure(lines: list[str]) -> tuple[list[Atom], float | None]:
    """The last structure and the last energy printed in `lines`: before an IRC, its TS's."""
    atoms: list[Atom] = []
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip() == _COORDINATES:
            atoms, _ = _read_coordinates(lines, i)
            break
    for line in reversed(lines):
        if line.startswith(_ENERGY) and len(line.split()) > 4:
            return atoms, float(line.split()[4])
    return atoms, None


def _read_irc_report(lines: list[str], run: IrcRun) -> tuple[dict[str, str], dict[int, int]]:
    """Reads into `run` what ORCA prints about an IRC: the direction asked for, the direction
    of each path it followed, which of them reached a minimum, and the TS's energy where none
    is known yet. Returns the name of the trajectory it stored for each direction, and how many
    iterations each path ran."""
    trajectories: dict[str, str] = {}
    iterations: dict[int, int] = {}
    path = 0  # the path being followed, counted from 1; 0 before the first one starts
    for line in lines:
        if match := _IRC_REQUESTED.match(line):
            asked = match.group(1).lower()  # "forward", "backward" or "forward and backward"
            if " and " not in asked:
                named = [side for word, side in _IRC_SIDES.items() if word in asked]
                run.requested = named[0] if named else "both"
        elif match := _IRC_MAX_ITER.match(line):
            run.max_points = int(match.group(1))
        elif match := _IRC_STORED.match(line):
            trajectories[_IRC_SIDES[match.group(1)]] = match.group(2)
        elif match := _IRC_BLOCK.match(line):
            path += 1
            run.directions[path] = _IRC_SIDES[match.group(1).lower()]
        elif path and (match := _IRC_ITERATION.match(line)):
            iterations[path] = int(match.group(1)) + 1  # ORCA counts them from 0
        elif path and "THE IRC HAS CONVERGED" in line:
            run.endings.setdefault(path, "minimum")
        elif (match := _IRC_TS_SUMMARY.match(line)) and run.ts_energy is None:
            run.ts_energy = float(match.group(1))
    return trajectories, iterations


def _irc_ending(iterations: int | None, max_points: int | None, termination: str) -> str:
    """How a path ended that did not reach a minimum (see `IrcRun`). `iterations`: how many it
    ran, None when it never started."""
    if iterations is None:
        return "stopped"
    if max_points and iterations >= max_points:
        return "max_points"
    return "complete" if termination == "normal" else "stopped"


def _add_irc_points(
    contents: bytes, path: int, run: IrcRun, step: ParsedStep, ts: list[Atom]
) -> None:
    """Adds the structures of one direction's trajectory as the path's points, up to the first
    one whose atoms are not the TS's."""
    frames = _trajectory(contents.decode("utf-8", errors="replace"))
    for number, (atoms, energy) in enumerate(frames, start=1):
        if ts and [atom.element for atom in atoms] != [atom.element for atom in ts]:
            break
        structure = _add_structure(step, atoms, energy)
        run.points.append(IrcPoint(path, number, structure, energy, None))


# ---------- file ----------


def parse(text: str, companion: Companion | None = None) -> ParsedFile:
    if not looks_like_orca(text):
        raise NotOrcaOutput("not an ORCA output file")
    lines = text.splitlines()
    version = _version(lines)
    words, echoed = _read_input(lines)
    held = _constraints(echoed)
    multiplicity = _printed_multiplicity(lines)
    route = parse_keywords(words, multiplicity, echoed) if words else None
    if route is not None and any(re.match(r"^scan\b", line) for line in echoed):
        route.job_type = "other"  # a %geom scan (A18)
    termination = _termination(lines)
    lines, has_later_jobs = _first_job(lines)

    steps: list[ParsedStep] = []
    parts = _split_steps(lines, route)
    for number, (part, job_type) in enumerate(parts, start=1):
        step = ParsedStep(index=number)
        if route is not None:
            step.route = replace(route, job_type=job_type, compound_freq=False)
        _StepReader(part, step).read()
        # A step followed by another one finished; the last one ends with the file.
        step.termination = "normal" if number < len(parts) else termination
        if step.job_type == "other":
            _read_irc(part, step, companion)
        steps.append(step)

    previous: ParsedStep | None = None
    for step in steps:
        if previous is not None:
            _carry_over(previous, step)
        _complete(step, lines, echoed)
        for description in held:  # D157
            add_constraint(step, description)
        step.missing = _missing_fields(step)
        if has_later_jobs:
            step.missing.append("jobs after the first ($new_job)")
        previous = step
    return ParsedFile(program=PROGRAM, version=version, steps=steps)


def _first_job(lines: list[str]) -> tuple[list[str], bool]:
    """A18: a multi-job input ($new_job) is read up to its second job; the rest is not imported.
    Returns the first job's lines and whether others follow it."""
    for i, line in enumerate(lines):
        if re.match(r"^\s*\$+\s+JOB NUMBER\s+2\b", line):
            return lines[:i], True
    return lines, False


def _split_steps(lines: list[str], route: Route | None) -> list[tuple[list[str], str]]:
    """The lines and job type of each step: two for an `opt freq` job, else one."""
    if route is None:
        return [(lines, "other")]
    if route.job_type in OPTIMIZATIONS and route.compound_freq:
        for i, line in enumerate(lines):
            if "*** OPTIMIZATION RUN DONE ***" in line:
                return [(lines[: i + 1], route.job_type), (lines[i + 1 :], "frequency")]
        # An optimization that never finished never started its frequency job.
    return [(lines, route.job_type)]


def _carry_over(previous: ParsedStep, step: ParsedStep) -> None:
    """Gives the frequency step of an `opt freq` job what ORCA printed only before it: the
    charge and multiplicity, the final structure and its energy."""
    if step.charge is None:
        step.charge, step.multiplicity = previous.charge, previous.multiplicity
    if not step.geometries and previous.geometries:
        step.geometries = [previous.geometries[-1]]
    if step.scf_energy is None:
        step.scf_energy = previous.scf_energy
        # D162: the frequency job of an `opt freq` runs no SCF of its own.
        if S2 not in step.printed:
            for key in SPIN_KEYS:
                if key in previous.printed:
                    step.printed[key] = previous.printed[key]


def _complete(step: ParsedStep, lines: list[str], echoed: list[str]) -> None:
    """Fills in what a step takes from the whole job, its `lines` and its `echoed` input: the
    thermochemistry's model, the solvation, a scan's coordinates and, where the step printed
    none, the charge. An optimization that never said it converged did not."""
    if step.charge is None:
        step.charge, step.multiplicity = _charge_from_input(echoed)
    _thermo_model(step, echoed)
    _read_solvation(lines, step)
    if step.job_type in OPTIMIZATIONS:
        step.optimization_converged = bool(step.optimization_converged)
    else:
        step.optimization_converged = None
    if step.route is not None:
        step.resolved_basis = step.route.basis
    if step.scan:
        step.scan_coordinates = _scan_coordinates(echoed)
        for atoms in step.scan_coordinates:
            add_constraint(step, f"scan {coordinate_name([str(atom) for atom in atoms])}")
        if not step.constraints:
            add_constraint(step, f"{step.scan} scan")


def _thermo_model(step: ParsedStep, echoed: list[str]) -> None:
    """D163: the model of the printed G (qRRHO unless ORCA says Quasi RRHO False) and the scale
    factor ORCA printed, else the input's ScalFreq, else 1."""
    scale = step.printed.pop(FREQUENCY_SCALE, None)
    if scale is None:
        in_input = (_SCALFREQ.search(line) for line in echoed)
        scale = next((match.group(1) for match in in_input if match), None)
    model = step.printed.pop(G_MODEL, None) or "qRRHO"
    set_thermo_model(step, model, scale)


def _scan_coordinates(echoed: list[str]) -> list[list[int]]:
    """D135: the coordinates a `%geom Scan` block drives (`B 0 1 = 1.0, 2.0, 11`, or a list
    `B 0 1 [1.0 1.5 2.0]`), with ORCA's atoms from 0 counted from 1."""
    found: list[list[int]] = []
    inside = False
    for line in echoed:
        if re.match(r"^(%geom\s+)?scan\b", line):
            inside = True
            continue
        if inside and re.match(r"^end\b", line):
            break
        if inside and (match := re.match(r"^([bad])\s+((?:\d+\s+){2,4})[=\[]", line)):
            atoms = [int(a) + 1 for a in match.group(2).split()]
            if len(atoms) == {"b": 2, "a": 3, "d": 4}[match.group(1)]:
                found.append(atoms)
    return found


_CONSTRAINT = re.compile(r"\{\s*([bacd])\s+([^}]*?)\s+c\s*\}")


def _constraints(echoed: list[str]) -> list[str]:
    """D157: the coordinates and atoms a `%geom Constraints` block freezes (`{B 0 1 C}`, `{A 0
    1 2 1.5 C}`, `{C 3 C}` for an atom, `{C 0:5 C}`), with ORCA's atoms from 0 counted from 1."""
    found: list[str] = []
    for line in echoed:
        for match in _CONSTRAINT.finditer(line):
            atoms = []
            for word in match.group(2).split():
                if word.isdigit():
                    atoms.append(str(int(word) + 1))
                elif re.fullmatch(r"\d+:\d+", word):
                    first, last = (int(a) + 1 for a in word.split(":"))
                    atoms.append(f"{first}-{last}")
            letter = "X" if match.group(1) == "c" else match.group(1)
            if atoms:
                found.append(f"frozen {coordinate_name(atoms, letter)}")
    return found


def _charge_from_input(echoed: list[str]) -> tuple[int | None, int | None]:
    """The charge and multiplicity of the input's coordinate line, such as `* xyz 0 1`."""
    for line in echoed:
        if match := re.match(r"^\*\s*(xyz|int|gzmt|xyzfile|pdbfile)\s+(-?\d+)\s+(\d+)", line):
            return int(match.group(2)), int(match.group(3))
    return None, None


def _read_solvation(lines: list[str], step: ParsedStep) -> None:
    """The implicit solvation ORCA reports, which also covers %cpcm blocks (SMD, a solvent
    given only by its dielectric constant)."""
    if step.route is None:
        return
    start = next(
        (n for n, line in enumerate(lines) if line.strip() == "CPCM SOLVATION MODEL"), None
    )
    if start is None:
        return
    block = lines[start : start + 60]
    smd = any("SMD" in line for line in block) or any(
        "utilizes the SMD solvation module" in line for line in lines[:400]
    )
    solvent = epsilon = None
    for line in block:
        if line.startswith("Solvent:"):
            solvent = line.split("...")[-1].strip().lower()
        elif line.strip().startswith("Epsilon ") and "..." in line and epsilon is None:
            epsilon = line.split("...")[-1].strip()
    step.route.solvation_model = "SMD" if smd else (step.route.solvation_model or "CPCM")
    if step.route.solvation_model == "CPCMC":
        step.route.solvation_model = "CPCM"
    if solvent and solvent != "custom":
        step.route.solvent = solvent
    elif not step.route.solvent and epsilon:
        step.route.solvent = f"epsilon={epsilon}"


def _missing_fields(step: ParsedStep) -> list[str]:
    missing = []
    if step.route is None:
        missing += ["input keywords", "method", "basis set", "job type"]
    else:
        if not step.route.method:
            missing.append("method")
        if not step.route.basis and not has_built_in_basis(step.route.method or ""):
            missing.append("basis set")
    if step.charge is None:
        missing.append("charge and multiplicity")
    if not step.geometries:
        missing.append("geometry")
    if step.scf_energy is None and step.job_type != "other":
        missing.append("final single point energy")
    if step.job_type == "frequency":
        if not step.frequencies and not is_atom(step):
            missing.append("frequencies")
        for key, label in (("g", "free energy"), ("temperature", "temperature")):
            if key not in step.thermo:
                missing.append(label)
    return missing
