"""A CREST conformer search of a node's structure (D318d, A233, FR-LOC-26, FR-CLOUD-16): the
choices both places it can run share. The local job is `local_jobs.create_conformer_search`,
the cloud one `cloud_jobs.create_conformer_search`; the ensemble comes back through the CREST
import (FR-IMP-10), never by itself.
"""

from dataclasses import dataclass

from chembook3d import xyz
from chembook3d.models import Node
from chembook3d.services import nodes as node_service
from chembook3d.services import scan_path
from chembook3d.services.records import RecordError

LEVELS = {"gfn2": "GFN2-xTB", "gxtb": "g-xTB"}
DEFAULT_LEVEL = "gfn2"
DEFAULT_WINDOW = 6.0  # kcal/mol, CREST's own default (A233-3)
MAX_WINDOW = 30.0
WHERE = {"local": "This computer", "cloud": "Claude Code cloud session"}
KIND = "conformer_search"  # job["kind"] of the local job and the cloud job


@dataclass
class Choices:
    node: Node
    level: str  # "gfn2" or "gxtb"
    solvent: str | None  # xTB's ALPB name, GFN2-xTB only
    solvent_note: str  # what the search does about the node's solvent, for the dialog
    charge: int
    multiplicity: int
    window: float  # kcal/mol

    @property
    def level_label(self) -> str:
        return LEVELS[self.level]

    @property
    def level_text(self) -> str:
        """What the ensemble is computed at, as the import names it."""
        return f"{self.level_label}, " + (f"ALPB({self.solvent})" if self.solvent else "gas phase")


def solvent_for(node: Node, level: str = DEFAULT_LEVEL) -> tuple[str | None, str]:
    """xTB's ALPB solvent for the search and what is said of it: the implicit solvent of the
    node's latest calculation that has one, under the names Gaussian and ORCA give it; one ALPB
    has no parameters for, or no solvent at all, means gas phase, and g-xTB is gas phase."""
    named = None
    for calc in sorted(node.calculations, key=lambda c: c.created_at, reverse=True):
        if calc.level is not None and calc.level.solvent:
            named = calc.level.solvent.strip()
            break
    if level == "gxtb":
        extra = f" (the node's level uses {named})" if named else ""
        return None, "g-xTB runs in gas phase" + extra + "."
    if named is None:
        return None, "The node's level has no implicit solvent: the search runs in gas phase."
    name = named.lower().replace(" ", "")
    name = scan_path.SOLVENT_NAMES.get(name, name)
    if name in scan_path.ALPB_SOLVENTS:
        return name, f"The node's level uses {named}: ALPB({name}) is used."
    return None, (
        f"The node's level uses {named}, which xTB's ALPB has no parameters for: "
        "the search runs in gas phase."
    )


def check(
    node: Node,
    level: str = DEFAULT_LEVEL,
    window: float | None = None,
    charge: int | None = None,
    multiplicity: int | None = None,
) -> Choices:
    """The search's choices for `node`, refusing what cannot run: no coordinates, an unknown
    level, a window outside 0 to MAX_WINDOW, a multiplicity under 1 or one the charge and
    electrons rule out. Charge and multiplicity are the node's unless given (neutral singlet
    where it records none)."""
    atoms = node_service.atoms_of(node)
    if not atoms:
        raise RecordError(f'Node "{node.label}" has no coordinates')
    if level not in LEVELS:
        raise RecordError(f"Unknown level {level!r}; offered: {', '.join(LEVELS)}")
    window = DEFAULT_WINDOW if window is None else float(window)
    if not 0 < window <= MAX_WINDOW:
        raise RecordError(f"The energy window is between 0 and {MAX_WINDOW:g} kcal/mol")
    charge = int(charge if charge is not None else (node.charge or 0))
    multiplicity = int(multiplicity if multiplicity is not None else (node.multiplicity or 1))
    if multiplicity < 1:
        raise RecordError("The multiplicity is at least 1")
    electrons = sum(xyz.ELEMENTS.index(a.element) + 1 for a in atoms) - charge
    if electrons < 0 or (electrons - (multiplicity - 1)) % 2 or multiplicity - 1 > electrons:
        raise RecordError(
            f"Charge {charge} and multiplicity {multiplicity} do not fit the {electrons} "
            "electrons of this structure"
        )
    solvent, note = solvent_for(node, level)
    return Choices(node, level, solvent, note, charge, multiplicity, window)


def cloud_brief(choices: Choices, input_file: str) -> str:
    """The cloud job's "What to run" (FR-CLOUD-16): the choices by name, the command, and the
    three files to bring back."""
    node = choices.node
    spin = choices.multiplicity - 1
    common = f"--chrg {choices.charge} --uhf {spin} --ewin {choices.window:g} -T $(nproc)"
    if choices.level == "gxtb":
        level = "g-xTB (gas phase; the g-xTB build of xtb is installed for this job as `$GXTB_XTB`)"
        steps = (
            "Write `gxtb.toml` in the scratch folder:\n\n```toml\n[calculation]\n"
            '[[calculation.level]]\nmethod = "xtb"\nbinary = "<the value of $GXTB_XTB>"\n'
            'flags = "--gxtb"\n```\n\n'
            f"then run `crest {input_file} --input gxtb.toml {common} > crest.out 2>&1`."
        )
    else:
        solvent = f"ALPB({choices.solvent})" if choices.solvent else "gas phase"
        level = f"GFN2-xTB, {solvent}"
        flag = f" --alpb {choices.solvent}" if choices.solvent else ""
        steps = f"Run `crest {input_file} --gfn2{flag} {common} > crest.out 2>&1`."
    return (
        f'A CREST conformer search of the structure of node "{node.label}" '
        f"(`inputs/{input_file}`, {len(node_service.atoms_of(node))} atoms).\n\n"
        f"- Level: {level}. Run exactly this level; do not change it.\n"
        f"- Charge {choices.charge}, multiplicity {choices.multiplicity} "
        f"(`--chrg {choices.charge} --uhf {spin}`).\n"
        f"- Energy window: {choices.window:g} kcal/mol (`--ewin {choices.window:g}`).\n"
        "- Run CREST's default iMTD-GC search; no other calculation is asked for.\n\n"
        "Run it in a scratch folder outside the repository, with the structure copied there "
        f"as `{input_file}`. {steps} CREST takes minutes to hours and uses every core "
        "(`-T $(nproc)`); wait for it to end.\n\n"
        "Return in `outputs/`: `crest_conformers.xyz` (the ensemble), `crest.energies` and "
        "`crest.out` (CREST's whole standard output, the log). Nothing else. In `result.json` "
        'give status "done", a summary with the number of conformers in the ensemble and the '
        "lowest energy, and list the three files (program `crest`). If CREST fails, say so "
        'with status "failed" and put the end of the log in the summary.'
    )


def create_cloud_job(folder, investigation: str, choices: Choices) -> dict:
    """FR-CLOUD-16: write a cloud job (D93; nothing leaves this computer until it is started) of
    kind conformer search that holds the structure and the choices."""
    from chembook3d import cloud_jobs

    node = choices.node
    name = f"{node.label} conformer search"
    file = f"{cloud_jobs.slug(node.label, 60)}.xyz"
    inputs = [
        cloud_jobs.InputFile(
            name=file,
            text=node_service.to_xyz(node),
            description=f'node "{node.label}", {len(node_service.atoms_of(node))} atoms, '
            f"charge {choices.charge}, multiplicity {choices.multiplicity}",
            node_id=node.id,
        )
    ]
    extra = {
        "kind": KIND,
        "node_id": node.id,
        "node_label": node.label,
        "conformer_search": {
            "level": choices.level,
            "level_label": choices.level_label,
            "level_text": choices.level_text,
            "solvent": choices.solvent,
            "solvent_note": choices.solvent_note,
            "charge": choices.charge,
            "multiplicity": choices.multiplicity,
            "window": choices.window,
        },
        "needs_gxtb": choices.level == "gxtb",
    }
    return cloud_jobs.create_job(
        folder, name, cloud_brief(choices, file), inputs, investigation, extra
    )
