"""ioChem-BD's CML of a Gaussian output (D186).

ioChem-BD (https://www.iochem-bd.org) publishes calculations as CML in the compchem convention,
converted from the program's output; for Gaussian the deposit holds the input and this
`output.cml`, not the log. Each `cc:job` module is one Gaussian job (a --Link1-- step) and
becomes one ParsedStep, as `gaussian.parse` makes them, so the import treats both alike: the
route from the job's `g:keyword` parameters (read by `gaussian.parse_route`), the title, charge
and multiplicity, the structures (the job's first orientation and the final molecule), the SCF
energies, the optimizer's convergence tables, the GEN/GENECP basis set and pseudopotentials
printed by GFInput, the frequencies with their modes and the thermochemistry, ⟨S²⟩ from the
archive, and normal termination (the archive is written only when a job ends normally).

What the CML does not keep is not guessed: an optimization's intermediate structures (ioChem-BD
keeps the first and the last), a correlated method's total, a counterpoise or ONIOM total and a
scan's points are listed in ParsedStep.missing or left out, as for a log that lacks them.
"""

import re
import xml.etree.ElementTree as ET

from chembook3d.parsers import gaussian
from chembook3d.parsers.common import (
    NOT_STATIONARY,
    S2,
    S2_AFTER,
    Criterion,
    ParsedFile,
    ParsedStep,
    add_constraint,
    coordinate_name,
)
from chembook3d.xyz import Atom

CML = "{http://www.xml-cml.org/schema}"
TEMPLATE = "{http://www.xml-cml.org/schema/cmlx}templateRef"

# The thermochemistry Gaussian prints after a frequency job, by its CML name (hartree).
_THERMO = {
    "cc:zpe.correction": "zpe",
    "cc:zpe.thermalcorrener": "e_corr",
    "cc:zpe.thermalcorrenthalpy": "h_corr",
    "cc:zpe.thermalcorrgfe": "g_corr",
    "cc:zpe.sumelectzpe": "e_zpe",
    "cc:zpe.sumelectthermal": "e_thermal",
    "cc:zpe.sumelectthermalent": "h",
    "cc:zpe.sumelectthermalfe": "g",
}
_CRITERIA = {
    "maximum force": ("Maximum force", "Eh/bohr"),
    "rms force": ("RMS force", "Eh/bohr"),
    "maximum displacement": ("Maximum displacement", "bohr"),
    "rms displacement": ("RMS displacement", "bohr"),
}


class NotCml(ValueError):
    pass


def looks_like_cml(text: str) -> bool:
    head = text[:4000]
    return "<module" in head and "xml-cml.org/schema" in head and "compchem" in head


def _ref(element: ET.Element) -> str:
    return element.get("dictRef") or ""


def _template(element: ET.Element) -> str:
    return element.get(TEMPLATE) or ""


def _modules(parent: ET.Element, template: str) -> list[ET.Element]:
    """The modules anywhere inside `parent` made by one of ioChem-BD's templates, which are
    named after the Gaussian link whose output they hold (`l502.footer`)."""
    return [module for module in parent.iter(CML + "module") if _template(module) == template]


def _scalars(parent: ET.Element, ref: str) -> list[ET.Element]:
    return [scalar for scalar in parent.iter(CML + "scalar") if _ref(scalar) == ref]


def _values(element: ET.Element | None) -> list[str]:
    if element is None or not element.text:
        return []
    text = element.text.strip()
    return text.split(element.get("delimiter")) if element.get("delimiter") else text.split()


def _first(parent: ET.Element, ref: str) -> ET.Element | None:
    return next((e for e in parent.iter() if _ref(e) == ref), None)


def _text(parent: ET.Element | None, ref: str) -> str | None:
    if parent is None:
        return None
    found = _first(parent, ref)
    if found is None:
        return None
    if found.tag in (CML + "parameter", CML + "property"):
        found = found.find(CML + "scalar")
    return found.text.strip() if found is not None and found.text else None


def _float(value: str | None) -> float | None:
    try:
        return float(value.replace("D", "E")) if value is not None else None
    except ValueError:
        return None


def _section(job: ET.Element, ref: str) -> ET.Element | None:
    return next((c for c in job if _ref(c) == ref), None)


def _atoms(molecule: ET.Element) -> list[Atom]:
    atoms = []
    for atom in molecule.iter(CML + "atom"):
        element = atom.get("elementType")
        coordinates = [_float(atom.get(axis)) for axis in ("x3", "y3", "z3")]
        if element and all(c is not None for c in coordinates):
            atoms.append(Atom(element, *coordinates))
    return atoms


def _route(initialization: ET.Element | None) -> str | None:
    """The route as Gaussian echoes it, from the job's keywords (`#P`, `#` between lines)."""
    if initialization is None:
        return None
    words = []
    for parameter in initialization.iter(CML + "parameter"):
        if _ref(parameter) == "g:keyword":
            word = (parameter.findtext(CML + "scalar") or "").strip().strip("#").strip()
            if word:
                words.append(word)
    if not words:
        return None
    prefix = "#"
    if words[0].upper() in ("P", "N", "T"):
        prefix += words.pop(0).upper()
    return f"{prefix} " + " ".join(words)


def _basis(job: ET.Element) -> dict[int, str]:
    """The GFInput basis set, {center: shells}, as `gaussian._read_general_basis` keys it."""
    basis: dict[int, str] = {}
    for module in job.iter(CML + "module"):
        if _template(module) not in ("l301.basis2", "l302.basis2"):
            continue
        header = _text(module, "cc:diffuse") or ""
        for centers in module:
            if _template(centers) != "centers":
                continue
            numbers = [int(number) for number in _values(_first(centers, "cc:atomcount"))]
            lines = []
            for shell in centers:
                if _template(shell) == "shell":
                    lines += _shell_lines(shell)
            text = f"{header}\n" + "\n".join(lines)
            for number in numbers:
                basis[number] = text
    return basis


def _shell_lines(shell: ET.Element) -> list[str]:
    """One shell as Gaussian prints it: its type, number of primitives and scale factor, then
    each primitive's exponent and coefficients (two for an SP shell)."""
    title = [_text(shell, ref) or "" for ref in ("x:itype", "x:ngauss", "x:scale")]
    lines = [" ".join(title)]
    columns = [_values(column) for column in shell.iter() if _ref(column) == "x:coeficient"]
    for i, exponent in enumerate(_values(_first(shell, "x:exponent"))):
        coefficients = [column[i] for column in columns if i < len(column)]
        lines.append(" ".join([exponent, *coefficients]))
    return lines


def _pseudopotentials(job: ET.Element) -> dict[int, str]:
    """The pseudopotentials GFInput prints, {center: terms}, as
    `gaussian._read_pseudopotentials` keys them."""
    found: dict[int, str] = {}
    for module in _modules(job, "pseudopot"):
        for atom in module:
            serial = _text(atom, "cc:serial")
            if serial is None:
                continue
            if _first(atom, "cc:nopseudo") is not None:
                found[int(serial)] = "No pseudopotential on this center."
                continue
            lines = [_text(atom, "x:valelectrons") or ""]
            for params in _modules(atom, "params"):
                lines.append(_text(params, "cc:angmomentum") or "")
                columns = [
                    _values(_first(params, ref))
                    for ref in ("g:powerofr", "cc:basisexponent", "cc:expcoeff", "g:socoeff")
                ]
                lines += [" ".join(row) for row in zip(*columns, strict=False)]
            found[int(serial)] = "\n".join(line for line in lines if line)
    return found


def _criteria(table: ET.Element) -> tuple[list[Criterion], list[tuple[str, bool]]]:
    """The convergence table's rows as criteria, and as text with whether each was met."""
    names = table.findtext(f".//{CML}array[@dictRef='g:item']") or ""
    items = [i.strip() for i in names.split("|") if i.strip()]
    values = _values(table.find(f".//{CML}array[@dictRef='g:value']"))
    thresholds = _values(table.find(f".//{CML}array[@dictRef='g:threshold']"))
    met = _values(table.find(f".//{CML}array[@dictRef='g:converged']"))
    found, lines = [], []
    for n, item in enumerate(items):
        name, unit = _CRITERIA.get(" ".join(item.lower().split()), (item, ""))
        value = _float(values[n]) if n < len(values) else None
        threshold = _float(thresholds[n]) if n < len(thresholds) else None
        converged = met[n].upper() == "YES" if n < len(met) else None
        lines.append((f"{item} {values[n] if n < len(values) else ''}", bool(converged)))
        if value is not None:
            found.append(Criterion(name, value, threshold, converged, unit))
    return found, lines


def _held(job: ET.Element, step: ParsedStep) -> None:
    """D157: coordinates the optimizer's parameter table marks Scan or Frozen."""
    for table in job.iter(CML + "list"):
        if _template(table) not in ("length", "angle", "dihed"):
            continue
        derivs = (table.findtext(f"{CML}array[@dictRef='g:deriv']") or "").split("|")
        atoms = [
            _values(table.find(f"{CML}array[@dictRef='g:atom{k}']"))
            for k in range(1, 5)
            if table.find(f"{CML}array[@dictRef='g:atom{k}']") is not None
        ]
        for n, deriv in enumerate(derivs):
            action = deriv.strip().lower()
            if action not in ("scan", "frozen"):
                continue
            numbers = [column[n] for column in atoms if n < len(column)]
            letter = {"length": "B", "angle": "A", "dihed": "D"}[_template(table)]
            add_constraint(step, f"{action} {coordinate_name(numbers, letter)}")
            if action == "scan":
                step.scan = "relaxed"
                if [int(a) for a in numbers] not in step.scan_coordinates:
                    step.scan_coordinates.append([int(a) for a in numbers])


def _frequencies(finalization: ET.Element, step: ParsedStep) -> None:
    vibrations = _first(finalization, "cc:vibrations")
    if vibrations is None:
        return
    step.frequencies = [float(v) for v in _values(_first(vibrations, "cc:frequency"))]
    step.reduced_masses = [float(v) for v in _values(_first(vibrations, "cc:redmass"))]
    displacements = [float(v) for v in _values(_first(vibrations, "cc:displacement"))]
    count = len(step.frequencies)
    atoms = len(displacements) // (3 * count) if count else 0
    if atoms and len(displacements) == 3 * count * atoms:
        step.normal_modes = [
            [displacements[3 * (m * atoms + a) : 3 * (m * atoms + a) + 3] for a in range(atoms)]
            for m in range(count)
        ]


def _thermochemistry(finalization: ET.Element, step: ParsedStep) -> None:
    thermo = _first(finalization, "cc:thermochemistry")
    if thermo is not None:
        temperature, pressure = _float(_text(thermo, "cc:temp")), _float(_text(thermo, "cc:press"))
        if temperature is not None and pressure is not None:
            step.thermo["temperature"], step.thermo["pressure"] = temperature, pressure
            step.printed["temperature"] = (
                f"Temperature {temperature} Kelvin. Pressure {pressure} Atm."
            )
        if (symmetry := _text(thermo, "cc:symmnumber")) is not None:
            step.thermo["symmetry_number"] = int(float(symmetry))
        rottemp = _values(_first(thermo, "cc:rottemp"))
        if rottemp:
            step.thermo["rotational_temperatures"] = [float(v) for v in rottemp]
        rotconst = _values(_first(thermo, "cc:rotconst"))
        if rotconst:
            step.thermo["rotational_constants"] = [float(v) for v in rotconst]
        if (mass := _float(_text(thermo, "cc:molmass"))) is not None:
            step.thermo["molecular_mass"] = mass
            step.printed["molecular_mass"] = f"Molecular mass: {mass} amu."
    zeropoint = _first(finalization, "cc:zeropoint")
    if zeropoint is not None:
        for scalar in zeropoint.iter(CML + "scalar"):
            key = _THERMO.get(_ref(scalar))
            if key and (value := _float(scalar.text)) is not None:
                step.thermo[key] = value
                step.printed[key] = f"{_ref(scalar)} = {scalar.text.strip()}"


def _step(job: ET.Element, index: int) -> ParsedStep:
    step = ParsedStep(index=index)
    initialization = _section(job, "cc:initialization")
    calculation = _section(job, "cc:calculation")
    finalization = _section(job, "cc:finalization")
    # Written only when a job ends normally.
    archive = next(iter(_modules(job, "l9999.archive")), None)
    final_molecule = finalization.find(CML + "molecule") if finalization is not None else None

    route = _route(initialization)
    if route:
        step.route = gaussian.parse_route(route)
    step.title = _title(job)
    _charge(initialization, final_molecule, step)

    energies = _scf_energies(job)
    first_atoms = _first_structure(initialization, calculation)
    final_atoms = _atoms(final_molecule) if final_molecule is not None else []
    _add_structures(first_atoms, final_atoms, energies, step)
    step.scf_energy = energies[-1] if energies else _float(_text(archive, "cc:hfenergy"))

    _convergence(job, step)
    _held(job, step)
    basis, pseudopotentials = _basis(job), _pseudopotentials(job)
    if basis and step.geometries:
        step.basis_definition = gaussian._element_basis(step.geometries[0], basis, pseudopotentials)
    if finalization is not None:
        _frequencies(finalization, step)
        _thermochemistry(finalization, step)
    if archive is not None:
        step.termination = "normal"
        _spin(archive, step)
    _drop_energy_of_another_kind(step)
    return step


def _title(job: ET.Element) -> str | None:
    for module in _modules(job, "l101.title"):
        for scalar in module.iter(CML + "scalar"):
            if scalar.text:
                return scalar.text.strip()
    return None


def _charge(
    initialization: ET.Element | None, final_molecule: ET.Element | None, step: ParsedStep
) -> None:
    """The charge and multiplicity as the job starts, else those of its final structure."""
    if initialization is not None:
        charge = _text(initialization, "g:charge")
        multiplicity = _text(initialization, "g:mult")
        if charge is not None and multiplicity is not None:
            step.charge, step.multiplicity = int(charge), int(multiplicity)
    if step.charge is None and final_molecule is not None:
        charge = final_molecule.get("formalCharge")
        if charge is not None:
            step.charge = int(charge)
            step.multiplicity = int(final_molecule.get("spinMultiplicity") or 1)


def _scf_energies(job: ET.Element) -> list[float]:
    """Every SCF energy of the job, in order; "rbhflyp" is its name whatever the method."""
    found = []
    for module in _modules(job, "l502.footer"):
        for scalar in _scalars(module, "g:rbhflyp"):
            energy = _float(scalar.text)
            if energy is not None:
                found.append(energy)
    return found


def _first_structure(*sections: ET.Element | None) -> list[Atom]:
    """The job's first orientation, from the first of its sections that has one."""
    for section in sections:
        if section is None:
            continue
        for molecule in section.iter(CML + "molecule"):
            atoms = _atoms(molecule)
            if atoms:
                return atoms
    return []


def _add_structures(
    first: list[Atom], final: list[Atom], energies: list[float], step: ParsedStep
) -> None:
    """The job's first structure, then its final one if that is another (ioChem-BD keeps no
    others), with the first and the last SCF energy."""
    if first:
        step.geometries.append(first)
        step.geometry_energies.append(energies[0] if energies else None)
    if final and final != first:
        step.geometries.append(final)
        step.geometry_energies.append(energies[-1] if energies else None)
    step.geometry_points = [None] * len(step.geometries)


def _convergence(job: ET.Element, step: ParsedStep) -> None:
    """The optimizer's convergence tables (the last is the final structure's) and its verdict,
    which after a frequency job says whether the structure is a stationary point."""
    said = [(scalar.text or "").strip() for scalar in _scalars(job, "g:optimization")]
    stationary = any(
        "Stationary point found" in text or "Optimization completed" in text for text in said
    )
    if step.job_type in ("optimization", "ts_optimization"):
        step.optimization_converged = stationary
        if stationary and step.geometries:
            step.converged_geometries = [len(step.geometries) - 1]

    tables = _modules(job, "l103.itemconverge")
    if not tables:
        return
    criteria, rows = _criteria(tables[-1])
    changes = _scalars(job, "g:predchange")
    predicted = _float(changes[0].text) if changes else None
    if predicted is not None:
        criteria.append(Criterion("Predicted energy change", predicted, None, None, "Eh"))
    if step.geometries:
        step.geometry_criteria = [[] for _ in step.geometries]
        step.geometry_criteria[-1] = criteria
    if step.job_type == "frequency" and rows and not stationary:
        unmet = [text for text, met in rows if not met]
        step.printed[NOT_STATIONARY] = "; ".join(unmet) or "no stationary point found"


def _spin(archive: ET.Element, step: ParsedStep) -> None:
    """D162: ⟨S²⟩, and its value after annihilation of the first spin contaminant."""
    before, after = _text(archive, "x:S2"), _text(archive, "x:S2A")
    if before is not None:
        step.printed[S2] = before
        if after is not None:
            step.printed[S2_AFTER] = after


def _drop_energy_of_another_kind(step: ParsedStep) -> None:
    """The CML keeps only SCF energies. Where the step's own energy is another total, it has
    none, and says what is missing."""
    route = step.route
    if route is None:
        return
    if gaussian.correlated_total_of(route.method) is not None:
        step.scf_energy, step.correlated_missing = None, True  # D153: never the reference's
    elif route.excited:
        # D327: the energies kept are the ground state's.
        step.scf_energy = None
        step.geometry_energies = [None] * len(step.geometry_energies)
        step.energy_missing = "excited-state energy (not kept in the CML)"
    elif route.counterpoise:
        step.scf_energy = None
        step.energy_missing = "counterpoise-corrected energy (not kept in the CML)"
    elif gaussian.is_oniom(route.method):
        step.scf_energy = None
        step.energy_missing = "ONIOM extrapolated energy (not kept in the CML)"


def _version(root: ET.Element) -> str | None:
    found = _text(root, "cc:version")
    match = re.search(r"G(\d+)Rev([A-Z]\.\d+)", found or "")
    return f"{match.group(1)} Rev. {match.group(2)}" if match else found


def parse(text: str) -> ParsedFile:
    if not looks_like_cml(text):
        raise NotCml("not a CML file in the compchem convention")
    if "<!DOCTYPE" in text[:4000] or "<!ENTITY" in text:
        raise NotCml("a CML file with a document type definition is not read")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise NotCml(f"not well-formed XML ({exc})") from exc
    program = _text(root, "cc:program") or ""
    if not program.lower().startswith("gaussian"):
        raise NotCml(f"only CML of Gaussian outputs is read, not of {program or 'this program'}")
    jobs = [m for m in root.iter(CML + "module") if _ref(m) == "cc:job"]
    steps = [_step(job, n) for n, job in enumerate(jobs, start=1)]
    _carry(steps)
    gaussian._carry_forward(steps)
    gaussian._thermo_models(steps)
    for step in steps:
        step.missing = gaussian._missing_fields(step)
    return ParsedFile(program=gaussian.PROGRAM, version=_version(root), steps=steps)


def _carry(steps: list[ParsedStep]) -> None:
    """A job that reads its structure from the checkpoint names no charge and multiplicity in
    the CML: it keeps the one before's, as Gaussian does."""
    state: tuple[int | None, int | None] = (None, None)
    for step in steps:
        if step.charge is None:
            step.charge, step.multiplicity = state
        state = (step.charge, step.multiplicity)
