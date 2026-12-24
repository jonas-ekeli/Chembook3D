"""xTB output parser (FR-IMP-07, docs/spec/05 §3; D64).

The level of theory is the Hamiltonian xTB prints (GFN2-xTB, GFN1-xTB, GFN-FF…) with the
implicit solvation given on the command line (`--alpb water`); xTB has no separate basis set.
The job type also comes from the command line: `--opt`, `--hess` and `--ohess` (an
optimization followed by a frequency job, read as two steps like Gaussian's `opt freq`).

xTB prints no coordinates for a single point or a frequency job (they are in the input file),
so such steps have no geometry and can only be imported onto an existing node (A15). An
optimization prints its final structure.

A relaxed scan (`$scan`) writes the optimized structure of each point to `xtbscan.log`, not to
its output; that file, and the `path.xyz` a scan path job writes in the same layout, are read
by `parse_structures` as one relaxed scan (D112).

An optimization writes each cycle's structure, energy and gradient norm to `xtbopt.log`, which
is not imported (its results are in the output) but can be inspected (D123c,
`parse_optimization_log`).
"""

import re
import shlex
from dataclasses import replace
from typing import NamedTuple

from chembook3d.parsers.common import (
    Criterion,
    ParsedFile,
    ParsedStep,
    Route,
    add_constraint,
    coordinate_name,
    is_atom,
    set_thermo_model,
)
from chembook3d.xyz import ELEMENTS, Atom, element_of

PROGRAM = "xTB"
BOHR_ANGSTROM = 0.529177210903  # CODATA 2018

OPT_FLAGS = {"--opt", "-o", "--ohess"}
HESS_FLAGS = {"--hess", "--ohess", "--bhess"}
OTHER_FLAGS = {"--md", "--omd", "--metadyn", "--scan", "--path", "--modef", "--vip", "--vea",
               "--vipea", "--vomega", "--vfukui", "--stm", "--siman"}  # fmt: skip
SOLVATION_FLAGS = {"--alpb": "ALPB", "--gbsa": "GBSA", "-g": "GBSA", "--cosmo": "COSMO",
                   "--tmcosmo": "COSMO", "--cpcmx": "CPCM-X"}  # fmt: skip

_FLOAT = r"[-+]?\d+\.\d*(?:[EeDd][-+]?\d+)?"

# D123b: the energy change (Eh) and gradient norm (Eh/bohr) each optimization level converges
# below (xTB's `--opt LEVEL`, as its SETUP block prints them; normal is the default).
OPT_LEVELS = {
    "crude": (5e-4, 1e-2),
    "sloppy": (1e-4, 6e-3),
    "loose": (5e-5, 4e-3),
    "lax": (2e-5, 2e-3),
    "normal": (5e-6, 1e-3),
    "tight": (1e-6, 8e-4),
    "vtight": (1e-7, 2e-4),
    "extreme": (5e-8, 5e-5),
}
DEFAULT_LEVEL = "normal"


class NotXtbOutput(ValueError):
    pass


class OptimizationLog(ValueError):
    """xTB's optimization log (`xtbopt.log`): every optimizer step, not results."""


def looks_like_xtb(text: str) -> bool:
    head = text[:20000]
    return "x T B" in head and "xtb version" in head


def _call(lines: list[str]) -> list[str]:
    for line in lines[:400]:
        if "program call" in line and ":" in line:
            try:
                return shlex.split(line.split(":", 1)[1], posix=True)
            except ValueError:
                return line.split(":", 1)[1].split()
    return []


def _flag_value(args: list[str], *names: str) -> str | None:
    for n, arg in enumerate(args):
        for name in names:
            following = args[n + 1] if arg == name and n + 1 < len(args) else "-"
            # D325: the next word, a negative number too (`--chrg -1`), but never the next flag.
            if not following.startswith("-") or re.fullmatch(r"-\d+", following):
                return following
            if arg.startswith(name + "="):
                return arg.split("=", 1)[1]
    return None


# D325: the method flags xTB takes as one word.
METHOD_FLAGS = {"--gfn0": "GFN0-xTB", "--gfn1": "GFN1-xTB", "--gfn2": "GFN2-xTB",
                "--gfnff": "GFN-FF", "--gff": "GFN-FF"}  # fmt: skip


def _method(lines: list[str], args: list[str]) -> str | None:
    for line in lines[:2000]:
        if match := re.search(r":\s+Hamiltonian\s+(\S+)\s+:", line):
            return match.group(1)
    if any(line.strip() == "|                 G F N - F F                 |" for line in lines):
        return "GFN-FF"
    for arg in args:
        if arg in METHOD_FLAGS:
            return METHOD_FLAGS[arg]
    level = _flag_value(args, "--gfn")
    return METHOD_FLAGS.get(f"--gfn{level}", f"GFN{level}-xTB") if level else None


def route_from_call(args: list[str], method: str | None) -> Route:
    flags = set(args)
    route = Route(text=" ".join(args), method=method)
    if flags & OTHER_FLAGS:
        route.job_type = "other"
    elif flags & OPT_FLAGS:
        route.job_type = "optimization"
        route.compound_freq = "--ohess" in flags
    elif flags & HESS_FLAGS:
        route.job_type = "frequency"
    else:
        route.job_type = "single_point"
    for flag, model in SOLVATION_FLAGS.items():
        if flag in flags or any(a.startswith(flag + "=") for a in args):
            route.solvation_model = model
            route.solvent = (_flag_value(args, flag) or "").lower() or None
            break
    return route


def _read_final_structure(lines: list[str], start: int) -> list[Atom]:
    """`final structure:` at lines[start]: an xyz block, or Turbomole `$coord` in bohr."""
    i = start + 1
    while i < len(lines) and (not lines[i].strip() or set(lines[i].strip()) == {"="}):
        i += 1
    if i >= len(lines):
        return []
    atoms = []
    if lines[i].strip().startswith("$coord"):
        i += 1
        while i < len(lines) and not lines[i].strip().startswith("$"):
            parts = lines[i].split()
            element = element_of(parts[3]) if len(parts) >= 4 else None
            if element is None:
                return []
            x, y, z = (float(v) * BOHR_ANGSTROM for v in parts[:3])
            atoms.append(Atom(element, x, y, z))
            i += 1
        return atoms
    if not lines[i].strip().isdigit():
        return []
    count = int(lines[i].strip())
    for line in lines[i + 2 : i + 2 + count]:
        parts = line.split()
        element = element_of(parts[0]) if len(parts) == 4 else None
        if element is None:
            return []
        atoms.append(Atom(element, *(float(v) for v in parts[1:])))
    return atoms if len(atoms) == count else []


def _read_values(lines: list[str], start: int, pattern: re.Pattern[str]) -> list[str]:
    """The words of the table under lines[start], whose rows match `pattern`."""
    values: list[str] = []
    for line in lines[start + 1 :]:
        match = pattern.match(line)
        if match is None:
            break
        values += match.group(1).split()
    return values


NO_VIBRATION = 1.0  # cm⁻¹: xTB's thermochemistry counts no smaller frequency as a vibration
_EIGVAL = re.compile(r"^eigval :\s+(.*)$")
_MASSES = re.compile(r"^\s+(\d+:.*)$")
_SUMMARY = {
    "energy": re.compile(r"^\s+:: total energy\s+(" + _FLOAT + ") Eh"),
    "zpe": re.compile(r"^\s+:: zero point energy\s+(" + _FLOAT + ") Eh"),
    "g_corr": re.compile(r"^\s+:: G\(RRHO\) contrib\.\s+(" + _FLOAT + ") Eh"),
    "total": re.compile(r"^\s+\| TOTAL ENERGY\s+(" + _FLOAT + ") Eh"),
    "h": re.compile(r"^\s+\| TOTAL ENTHALPY\s+(" + _FLOAT + ") Eh"),
    "g": re.compile(r"^\s+\| TOTAL FREE ENERGY\s+(" + _FLOAT + ") Eh"),
}
# D123b: an optimization cycle's energy and change, and its gradient norm; the thresholds in
# the SETUP block.
_CYCLE_ENERGY = re.compile(
    r"^ \* total energy\s*:\s*" + _FLOAT + r" Eh\s+change\s+(" + _FLOAT + ")"
)
_CYCLE_GNORM = re.compile(r"^\s+gradient norm\s*:\s*(" + _FLOAT + ")")
_ENERGY_THRESHOLD = re.compile(r"^\s+:\s+energy convergence\s+(" + _FLOAT + ") Eh")
_GRADIENT_THRESHOLD = re.compile(r"^\s+:\s+grad\. convergence\s+(" + _FLOAT + ") Eh")
# The SETUP block of the thermochemistry.
_LINEAR = re.compile(r"^\s+:\s+linear\?\s+(true|false)")
_POINT_GROUP = re.compile(r"^\s+:\s+symmetry\s+(\S+)\s+:")
_SCALING = re.compile(r"^\s+:\s+scaling factor\s+(\d*\.?\d+)\s+:")
_SYMMETRY_NUMBER = re.compile(r"^\s+:\s+rotational number\s+(\d+)\s+:")


def criteria(change: float | None, gnorm: float | None, thresholds: tuple[float, float]):
    """D123b: what xTB's optimizer checks on a structure: the energy change from the previous
    cycle and the gradient norm, each below its threshold."""
    energy_threshold, gradient_threshold = thresholds
    found = []
    if change is not None:
        found.append(
            Criterion(
                "Energy change", change, energy_threshold, abs(change) < energy_threshold, "Eh"
            )
        )
    if gnorm is not None:
        found.append(
            Criterion(
                "Gradient norm", gnorm, gradient_threshold, gnorm < gradient_threshold, "Eh/bohr"
            )
        )
    return found


def _number(text: str) -> float:
    """A number `_FLOAT` matched; `float` refuses the D of a Fortran exponent."""
    return float(text.replace("D", "E").replace("d", "e"))


def thresholds_of(lines: list[str]) -> tuple[float, float] | None:
    """The optimization thresholds an output's SETUP block prints, if it has one."""
    energy = gradient = None
    for line in lines:
        if energy is None and (match := _ENERGY_THRESHOLD.match(line)):
            energy = _number(match.group(1))
        elif gradient is None and (match := _GRADIENT_THRESHOLD.match(line)):
            gradient = _number(match.group(1))
        if energy is not None and gradient is not None:
            return energy, gradient
    return None


def _vibrations(values: list[float], linear: bool | None, atom_count: int | None) -> list[int]:
    """D325: which of the printed frequencies are vibrations, as indexes: all but the 6
    translations and rotations (5 for a linear molecule), which the projection leaves near zero
    but not always at 0.00. In the whole list of 3N they are the smallest; in any other list (cut
    off, or the size not known) only values as small as xTB itself leaves out are."""
    zero = 5 if linear else 6
    smallest = sorted(range(len(values)), key=lambda n: abs(values[n]))[:zero]
    if linear is None or atom_count is None or len(values) != 3 * atom_count:
        smallest = [n for n in smallest if abs(values[n]) <= NO_VIBRATION]
    return [n for n in range(len(values)) if n not in smallest]


def _atom_count(lines: list[str]) -> int | None:
    """The number of atoms, from the element table (`1  6 C   1-6, 11, 12`) of the setup."""
    rows = iter(lines[:2000])
    if not any(line.split() == ["ID", "Z", "sym.", "atoms"] for line in rows):
        return None
    atoms: list[int] = []
    for line in rows:
        if not line.strip():
            break
        listed = re.sub(r"^\s*\d+\s+\d+\s+[A-Za-z]+", "", line)
        atoms += [int(n) for n in re.findall(r"\d+", listed)]
    return max(atoms, default=None)


class _StepReader:
    """Reads one job step of an output into `step`, line by line, as Gaussian's reader does.

    `read` shows each line to the `_read_…` methods in the order of `_LINE_READERS`; the first
    one that knows the line keeps what it says and returns True. When the lines run out, the
    `_settle_…` methods decide what the step's energy, convergence and vibrations are."""

    def __init__(self, lines: list[str], step: ParsedStep, atom_count: int | None):
        """`atom_count`: None when it is not known, or atoms are frozen (see `_vibrations`)."""
        self.lines = lines
        self.this_line = 0  # the index of the line being read
        self.step = step
        self.atom_count = atom_count
        # The energy of the last summary block (`:: total energy`), and the total of the closing
        # table, which counts when it is there.
        self.summary_energy: float | None = None
        self.closing_energy: float | None = None
        # D123b: the last optimization cycle's energy change and gradient norm.
        self.cycle_change: float | None = None
        self.cycle_gnorm: float | None = None
        # As printed, with the translations and rotations.
        self.frequencies: list[float] = []
        self.reduced_masses: list[float] = []
        self.linear: bool | None = None  # None until the thermo setup says
        self.scale: str | None = None  # D163: the "scaling factor" of the thermo setup

    def read(self) -> None:
        for index, line in enumerate(self.lines):
            self.this_line = index
            for read_line in self._LINE_READERS:
                if read_line(self, line):
                    break

        self._settle_energy()
        self._settle_criteria()
        self._settle_vibrations()
        self._settle_thermochemistry()

    # ---------- one line at a time ----------

    def _read_cycle(self, line: str) -> bool:
        if match := _CYCLE_ENERGY.match(line):
            self.cycle_change = _number(match.group(1))
            self.cycle_gnorm = None  # this cycle's is still to come
        elif self.cycle_change is not None and (match := _CYCLE_GNORM.match(line)):
            self.cycle_gnorm = _number(match.group(1))
        else:
            return False
        return True

    def _read_optimization_result(self, line: str) -> bool:
        if line.strip() == "final structure:":
            atoms = _read_final_structure(self.lines, self.this_line)
            if atoms:
                self.step.geometries.append(atoms)
        elif "GEOMETRY OPTIMIZATION CONVERGED" in line:
            self.step.optimization_converged = True
        elif "FAILED TO CONVERGE GEOMETRY OPTIMIZATION" in line:
            self.step.optimization_converged = False
        else:
            return False
        return True

    def _read_vibrations(self, line: str) -> bool:
        """The first table of frequencies and the first of reduced masses."""
        title = line.strip()
        if title.startswith("projected vibrational frequencies") and not self.frequencies:
            values = _read_values(self.lines, self.this_line, _EIGVAL)
            self.frequencies = [float(value) for value in values]
        elif title == "reduced masses (amu)" and not self.reduced_masses:
            words = _read_values(self.lines, self.this_line, _MASSES)  # `1: 11.52 2: 9.87 …`
            self.reduced_masses = [float(word) for word in words if not word.endswith(":")]
        else:
            return False
        return True

    def _read_thermo_setup(self, line: str) -> bool:
        if match := _LINEAR.match(line):
            self.linear = match.group(1) == "true"
        elif match := _POINT_GROUP.match(line):
            self.step.thermo["point_group"] = match.group(1).upper()
        elif match := _SCALING.match(line):
            self.scale = match.group(1)
        elif match := _SYMMETRY_NUMBER.match(line):
            self.step.thermo["symmetry_number"] = int(match.group(1))
        else:
            return False
        return True

    def _read_temperature(self, line: str) -> bool:
        """The temperature, from the first row of the table T/K, H(0)-H(T)+PV, H(T), T*S, G(T),
        two lines below its column titles."""
        if not (line.strip().startswith("T/K") and "G(T)/Eh" in line):
            return False
        first_row = self.this_line + 2
        if first_row < len(self.lines) and "temperature" not in self.step.thermo:
            values = self.lines[first_row].split()
            if len(values) == 5:
                self.step.thermo["temperature"] = float(values[0])
        return True

    def _read_summary(self, line: str) -> bool:
        """The energies of the summary block and of the closing table."""
        for key, pattern in _SUMMARY.items():
            match = pattern.match(line)
            if match is None:
                continue
            value = _number(match.group(1))
            if key == "energy":
                self.summary_energy = value
            elif key == "total":
                self.closing_energy = value
            else:
                self.step.thermo[key] = value
                self.step.printed[key] = line.strip().strip("|: ")
            return True
        return False

    _LINE_READERS = (
        _read_cycle,
        _read_optimization_result,
        _read_vibrations,
        _read_thermo_setup,
        _read_temperature,
        _read_summary,
    )

    # ---------- when every line has been read ----------

    def _settle_energy(self) -> None:
        self.step.scf_energy = self.closing_energy
        if self.closing_energy is None:
            self.step.scf_energy = self.summary_energy

    def _settle_criteria(self) -> None:
        """The final structure is the last cycle's: its energy change and gradient norm."""
        thresholds = thresholds_of(self.lines)
        if not self.step.geometries or self.cycle_change is None or thresholds is None:
            return
        self.step.geometry_criteria = [[] for _ in self.step.geometries]
        self.step.geometry_criteria[-1] = criteria(self.cycle_change, self.cycle_gnorm, thresholds)

    def _settle_vibrations(self) -> None:
        kept = _vibrations(self.frequencies, self.linear, self.atom_count)
        self.step.frequencies = [self.frequencies[i] for i in kept]
        if len(self.reduced_masses) == len(self.frequencies):
            self.step.reduced_masses = [self.reduced_masses[i] for i in kept]

    def _settle_thermochemistry(self) -> None:
        """Adds what xTB does not print: a linear molecule's point group, and the enthalpy's
        correction and the zero-point corrected energy, both relative to the step's energy."""
        thermo, energy = self.step.thermo, self.step.scf_energy
        if self.linear and thermo.get("point_group") != "C*V":
            thermo["point_group"] = "D*H"
        if "h" in thermo and energy is not None:
            thermo["h_corr"] = thermo["h"] - energy
        if "zpe" in thermo and energy is not None:
            thermo["e_zpe"] = energy + thermo["zpe"]
        # D163: xTB's G is its modified RRHO (low modes mixed with free rotors, "rotor cutoff").
        set_thermo_model(self.step, "mRRHO", self.scale)


_CONSTRAINING = re.compile(r"^\s*constraining\s+(\w+)((?:\s+\d+)+)", re.IGNORECASE)
_FROZEN_ATOMS = re.compile(r"^frozen atoms in %\s*:\s*\S+\s+(\d+)")


def constraints_of(lines: list[str]) -> list[str]:
    """D157: what an `--input` file's `$constrain`, `$fix` and `$scan` held, as xTB reports it:
    each "constraining bond 1 2 to …" line, the frozen atoms of its Hessian and a relaxed
    scan."""
    found: list[str] = []
    for line in lines:
        if match := _CONSTRAINING.match(line):
            atoms = match.group(2).split()
            name = coordinate_name(atoms) if 2 <= len(atoms) <= 4 else f"{match.group(1)}"
            found.append(f"constrained {name}")
        elif (match := _FROZEN_ATOMS.match(line)) and int(match.group(1)):
            count = int(match.group(1))
            found.append(f"{count} frozen atom{'s' if count > 1 else ''}")
        elif line.strip() == "RELAXED SCAN":
            found.append("relaxed scan")
    return list(dict.fromkeys(found))


def _termination(lines: list[str]) -> str:
    tail = lines[-80:]
    if any("abnormal termination" in line or "#ERROR!" in line for line in tail):
        return "abnormal"
    return "normal" if any("* finished run on" in line for line in tail) else "abnormal"


def _charge_multiplicity(lines: list[str], args: list[str]) -> tuple[int | None, int | None]:
    """The charge and multiplicity of the command line `args`, else as the output prints them."""
    charge = _int(_flag_value(args, "--chrg", "-c"))
    if charge is None:
        charge = _printed_charge(lines)
    electrons = _printed_electrons(lines)
    unpaired = _int(_flag_value(args, "--uhf", "-u"))
    if unpaired is not None:
        return charge, unpaired + 1
    if electrons is None:
        return charge, None
    return charge, _lowest_multiplicity(electrons)


def _printed_charge(lines: list[str]) -> int | None:
    for line in lines:
        if match := re.match(r"^\s+:: total charge\s+(" + _FLOAT + ") e", line):
            return round(_number(match.group(1)))
    return None


def _printed_electrons(lines: list[str]) -> int | None:
    for line in lines[:2000]:
        if match := re.search(r":\s+# electrons\s+(\d+)\s+:", line):
            return int(match.group(1))
    return None


def _lowest_multiplicity(electrons: int) -> int:
    """xTB's default: all electrons paired, or one unpaired for an odd count."""
    return 1 if electrons % 2 == 0 else 2


def _version(lines: list[str]) -> str | None:
    for line in lines[:100]:
        if match := re.search(r"xtb version (\S+)", line):
            return match.group(1)
    return None


def parse(text: str) -> ParsedFile:
    if not looks_like_xtb(text):
        raise NotXtbOutput("not an xTB output file")
    lines = text.splitlines()
    version = _version(lines)
    args = _call(lines)
    route = route_from_call(args, _method(lines, args))
    charge, multiplicity = _charge_multiplicity(lines, args)
    termination = _termination(lines)
    held = constraints_of(lines)  # D157: held for the whole run, its Hessian included

    # Frozen atoms leave other zeros than the translations and rotations, not 6 of them.
    frozen = any("frozen atom" in description for description in held)
    atom_count = None if frozen else _atom_count(lines)

    parts = [(lines, route.job_type)]
    if route.compound_freq:
        hessian = next((n for n, line in enumerate(lines) if "Numerical Hessian" in line), None)
        if hessian is not None:
            parts = [(lines[:hessian], "optimization"), (lines[hessian:], "frequency")]

    steps: list[ParsedStep] = []
    for number, (part, job_type) in enumerate(parts, start=1):
        step_route = replace(route, job_type=job_type, compound_freq=False)
        step = ParsedStep(index=number, route=step_route, charge=charge, multiplicity=multiplicity)
        _StepReader(part, step, atom_count).read()
        # A step followed by another one finished; the last one ends with the file.
        step.termination = "normal" if number < len(parts) else termination
        if steps and not step.geometries and steps[-1].geometries:
            step.geometries = [steps[-1].geometries[-1]]
        if job_type == "optimization":
            step.optimization_converged = bool(step.optimization_converged)
        else:
            step.optimization_converged = None
        for description in held:
            add_constraint(step, description)
        step.missing = _missing_fields(step)
        steps.append(step)
    return ParsedFile(program=PROGRAM, version=version, steps=steps)


def _missing_fields(step: ParsedStep) -> list[str]:
    missing = []
    if step.route is None or not step.route.method:
        missing.append("method")
    if step.charge is None:
        missing.append("charge and multiplicity")
    if not step.geometries:
        missing.append("geometry")
    if step.scf_energy is None and step.job_type != "other":
        missing.append("total energy")
    if step.job_type == "frequency":
        if not step.frequencies and not is_atom(step):
            missing.append("frequencies")
        if "g" not in step.thermo:
            missing.append("free energy")
    return missing


# ---------- relaxed scans and scan paths (D112) ----------

SCAN_ROUTE = "relaxed scan"  # the route text of every calculation read from such a file
DEFAULT_METHOD = "GFN2-xTB"  # xTB's default Hamiltonian
_COMMENT_KEY = re.compile(r"(\w+):\s*(\S+)")


def _comment(line: str) -> tuple[dict[str, str], list[str]]:
    """`energy: -15.4 gnorm: 0.0004 xtb: 6.7.1 (edcfbbe) stage: 2 call: xtb a.xyz --opt`: the
    keys before `call:` and the command line after it."""
    head, _, call = line.partition("call:")
    keys = {k.lower(): v for k, v in _COMMENT_KEY.findall(head)}
    if not call.strip():
        return keys, []
    try:
        return keys, shlex.split(call.strip(), posix=True)
    except ValueError:
        return keys, call.split()


def looks_like_structures(text: str) -> bool:
    """A multi-structure xyz whose comment lines start with `energy:`, as xTB writes them."""
    lines = text.lstrip("\ufeff").splitlines()
    return (
        len(lines) >= 3
        and lines[0].strip().isdigit()
        and lines[1].strip().startswith("energy:")
        and "energy" in _comment(lines[1])[0]
    )


def ran_relaxed_scan(text: str) -> bool:
    """An xTB output of a run that wrote a relaxed scan to xtbscan.log."""
    return looks_like_xtb(text) and "RELAXED SCAN" in text


def _float(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


class _Frame(NamedTuple):
    """One structure of such a file: its atoms and what its comment line says (`_comment`)."""

    keys: dict[str, str]
    call: list[str]
    atoms: list[Atom]


def _frames(text: str) -> tuple[list[_Frame], bool]:
    """Every whole structure in the file, and whether the file ended inside one."""
    lines = text.lstrip("\ufeff").splitlines()
    frames: list[_Frame] = []
    i = 0
    while i < len(lines):
        header = lines[i].strip()
        if not header:
            i += 1
            continue
        if not header.isdigit() or i + 1 >= len(lines):
            return frames, True
        count = int(header)
        keys, call = _comment(lines[i + 1])
        atoms = _frame_atoms(lines[i + 2 : i + 2 + count])
        if len(atoms) != count:
            return frames, True
        if frames and not _same_elements(atoms, frames[0].atoms):
            raise NotXtbOutput(f"structure {len(frames) + 1} has different atoms")
        frames.append(_Frame(keys, call, atoms))
        i += 2 + count
    return frames, False


def _frame_atoms(rows: list[str]) -> list[Atom]:
    """The atoms of a structure's rows, up to the first row that is not a whole atom."""
    atoms: list[Atom] = []
    for row in rows:
        words = row.split()
        element = element_of(words[0]) if len(words) >= 4 else None
        if element is None:
            break
        try:
            atoms.append(Atom(element, *(float(value) for value in words[1:4])))
        except ValueError:
            break
    return atoms


def _same_elements(some: list[Atom], others: list[Atom]) -> bool:
    return [atom.element for atom in some] == [atom.element for atom in others]


def representative(energies: list[float | None]) -> int:
    """D112: the point a path's node takes (0-based): the highest top, a point higher than
    the points on either side of it, never the first or last; else the middle point."""
    count = len(energies)
    tops = [
        n
        for n in range(1, count - 1)
        if None not in energies[n - 1 : n + 2]
        and energies[n] > energies[n - 1]
        and energies[n] > energies[n + 1]
    ]
    if tops:
        return max(tops, key=lambda n: (energies[n], -n))
    return (count - 1) // 2


def _same_structure(a: list[Atom], b: list[Atom], tolerance: float = 1e-4) -> bool:
    return len(a) == len(b) and all(
        p.element == q.element
        and abs(p.x - q.x) <= tolerance
        and abs(p.y - q.y) <= tolerance
        and abs(p.z - q.z) <= tolerance
        for p, q in zip(a, b, strict=True)
    )


def _ends_on(output: str, atoms: list[Atom]) -> bool:
    """Whether an xTB output's final structure, the first it prints as such, is `atoms`."""
    lines = output.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "final structure:":
            return _same_structure(_read_final_structure(lines, i), atoms)
    return False


def _scan_output(outputs: list[str], first: list[Atom]) -> str | None:
    """The xTB output that wrote this scan: the only one in the folder that ran a relaxed
    scan, or the one whose final structure (the optimized start) is the scan's first point."""
    scans = [text for text in outputs if ran_relaxed_scan(text)]
    if len(scans) == 1:
        return scans[0]
    return next((text for text in scans if _ends_on(text, first)), None)


def _electrons(atoms: list[Atom], charge: int) -> int:
    return sum(ELEMENTS.index(a.element) + 1 for a in atoms) - charge


def parse_structures(text: str, name: str = "", outputs: list[str] | None = None) -> ParsedFile:
    """An `xtbscan.log` or `path.xyz` as one relaxed scan whose points are its structures
    (D112). Its level of theory, charge and multiplicity come from a `call:` on its comment
    lines, else from the xTB output in `outputs` that ran the scan, else xTB's defaults."""
    frames, cut = _frames(text)
    if not frames:
        raise NotXtbOutput("no structures were found")
    first = frames[0]
    if "gnorm" in first.keys and "stage" not in first.keys and "xtbopt" in name.lower():
        raise OptimizationLog(
            f"{name} is xTB's optimization log. Import the xTB output of that run instead; "
            "its optimized structure and energy are there"
        )
    run = _scan_run(frames, outputs or [])
    charge = run.charge or 0
    multiplicity = run.multiplicity
    if multiplicity is None:
        multiplicity = _lowest_multiplicity(_electrons(first.atoms, charge))
    route = run.route
    route.job_type = "other"
    route.compound_freq = False
    route.text = f"{SCAN_ROUTE}: {route.text}" if route.text else SCAN_ROUTE

    energies = [_float(frame.keys.get("energy")) for frame in frames]
    stages = [_int(frame.keys.get("stage")) for frame in frames]
    chosen = representative(energies)
    step = ParsedStep(
        index=1,
        route=route,
        title=name or None,
        charge=charge,
        multiplicity=multiplicity,
        geometries=[frame.atoms for frame in frames],
        geometry_energies=energies,
        geometry_points=list(range(1, len(frames) + 1)),
        geometry_stages=stages if any(stage is not None for stage in stages) else [],
        converged_geometries=list(range(len(frames))),
        scan="relaxed",
        node_geometry=chosen,
        scf_energy=energies[chosen],
        optimization_converged=None,
        termination="abnormal" if cut else "normal",
        missing=run.missing,
    )
    if step.scf_energy is None:
        step.missing.append("total energy")
    return ParsedFile(program=PROGRAM, version=run.version, steps=[step])


class _ScanRun(NamedTuple):
    """What is known of the xTB run that wrote a scan; `missing`: what was taken as xTB's
    default instead."""

    route: Route
    charge: int | None
    multiplicity: int | None
    version: str | None
    missing: list[str]


def _scan_run(frames: list[_Frame], outputs: list[str]) -> _ScanRun:
    """The run that wrote a scan, from the first `call:` in its comment lines, else from its
    output among `outputs`."""
    version = frames[0].keys.get("xtb")
    call = next((frame.call for frame in frames if frame.call), [])
    if call:
        unpaired = _int(_flag_value(call, "--uhf", "-u"))
        return _ScanRun(
            route=route_from_call(call, _method([], call) or DEFAULT_METHOD),
            charge=_int(_flag_value(call, "--chrg", "-c")),
            multiplicity=unpaired + 1 if unpaired is not None else None,
            version=version,
            missing=[],
        )
    output = _scan_output(outputs, frames[0].atoms)
    if output is not None:
        lines = output.splitlines()
        args = _call(lines)
        route = route_from_call(args, _method(lines, args) or DEFAULT_METHOD)
        charge, multiplicity = _charge_multiplicity(lines, args)
        return _ScanRun(route, charge, multiplicity, version or _version(lines), [])
    missing = [
        f"level of theory (taken as {DEFAULT_METHOD}, gas phase)",
        "charge and multiplicity (taken as xTB's defaults)",
    ]
    return _ScanRun(Route(text="", method=DEFAULT_METHOD), None, None, version, missing)


# ---------- the optimization log (D123c) ----------


def is_optimization_log(text: str) -> bool:
    """`xtbopt.log`: structures whose comment lines carry `energy:` and `gnorm:` (a scan's
    `xtbscan.log` has no `gnorm:`, a scan path's `path.xyz` names its stages)."""
    if not looks_like_structures(text):
        return False
    keys = _comment(text.lstrip("\ufeff").splitlines()[1])[0]
    return "gnorm" in keys and "stage" not in keys


def wrote_optimization_log(text: str) -> bool:
    """An xTB output of an optimization that wrote `xtbopt.log`."""
    return looks_like_xtb(text) and thresholds_of(text.splitlines()[:2000]) is not None


def _optimization_output(outputs: list[str], last: list[Atom]) -> str | None:
    """The output beside the log that wrote it: the one whose final structure is the log's last,
    else the only optimization there."""
    for text in outputs:
        if _ends_on(text, last):
            return text
    return outputs[0] if len(outputs) == 1 else None


def parse_optimization_log(
    text: str, name: str = "", outputs: list[str] | None = None
) -> ParsedFile:
    """D123c: xTB's optimization log as one optimization whose structures are its cycles, each
    with its energy, energy change and gradient norm against the thresholds the output beside
    it printed (`outputs`: the xTB optimization outputs in its folder), else the normal
    level's. A log still being written ends on its last whole structure."""
    frames, cut = _frames(text)
    if not frames:
        raise NotXtbOutput("no structures were found")
    output = _optimization_output(outputs or [], frames[-1].atoms)
    lines = output.splitlines() if output is not None else []
    thresholds = thresholds_of(lines)
    missing = []
    if thresholds is None:
        thresholds = OPT_LEVELS[DEFAULT_LEVEL]
        missing.append(
            f"convergence thresholds (taken as xTB's {DEFAULT_LEVEL} level; the output of the "
            "run was not found beside it)"
        )
    call = next((frame.call for frame in frames if frame.call), []) or _call(lines)
    route = route_from_call(call, _method(lines, call) or DEFAULT_METHOD)
    route.job_type = "optimization"
    route.compound_freq = False
    charge, multiplicity = _charge_multiplicity(lines, call) if lines else (None, None)
    if charge is None:
        charge = _int(_flag_value(call, "--chrg", "-c")) or 0
    if multiplicity is None:
        multiplicity = _lowest_multiplicity(_electrons(frames[0].atoms, charge))

    cycle_criteria = _cycle_criteria(frames, thresholds)
    last = cycle_criteria[-1]
    converged = len(last) == 2 and all(criterion.converged for criterion in last)
    energies = [_float(frame.keys.get("energy")) for frame in frames]
    step = ParsedStep(
        index=1,
        route=route,
        title=name or None,
        charge=charge,
        multiplicity=multiplicity,
        geometries=[frame.atoms for frame in frames],
        geometry_energies=energies,
        geometry_criteria=cycle_criteria,
        converged_geometries=[len(frames) - 1] if converged else [],
        scf_energy=energies[-1],
        optimization_converged=converged,
        termination="abnormal" if cut or not converged else "normal",
        missing=missing,
    )
    version = frames[0].keys.get("xtb") or _version(lines)
    return ParsedFile(program=PROGRAM, version=version, steps=[step])


def _cycle_criteria(frames: list[_Frame], thresholds: tuple[float, float]) -> list[list[Criterion]]:
    """The convergence criteria of each cycle; the first one has no energy change."""
    found = []
    previous: float | None = None
    for frame in frames:
        energy = _float(frame.keys.get("energy"))
        change = energy - previous if energy is not None and previous is not None else None
        found.append(criteria(change, _float(frame.keys.get("gnorm")), thresholds))
        previous = energy
    return found
