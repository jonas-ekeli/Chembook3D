"""Local-only stand-ins for the two UiBKvant commands. No Gaussian or Slurm installation."""

import re
import sys
from pathlib import Path

from chembook3d import xyz

if __package__:
    from .preopt_fixture import WATER, write_completed_preopt
else:
    from preopt_fixture import WATER, write_completed_preopt


def linked_minimum_input(stem: str, atoms: list[str]) -> str:
    """Synthetic five-step minimum; the job fixture owns the routes and inline basis."""
    first = (
        f"%chk={stem}\n#p HF/Gen\n# SP\n\nStart\n\n0 1\n"
        + "\n".join(atoms)
        + "\n\nH O 0\nS 1 1.0\n 1.0 1.0\n****\n\n"
    )
    steps = [first]
    for job in ["SP", "Stable=(Opt,RRHF)", "Opt=Tight", "Freq"]:
        steps.append(
            f"%chk={stem}\n#p B3LYP/ChkBasis\n# Geom=Check Guess=Read\n# {job}"
            "\n\nContinue\n\n0 1\n\n"
        )
    return "--Link1--\n".join(steps)


# D271: a stand-in for the project generator on Saga. It takes the electronic state from the
# first two words of its job description and writes the five-step minimum for the XYZ.
NODE_GENERATOR = b"""#!/usr/bin/env python3
import sys
from pathlib import Path
jd, name, flag = sys.argv[1:]
assert flag == "nosub"
with open(Path.home() / "generator-calls", "a") as calls:
    print(name, file=calls)
words = Path(jd).read_text().split()
state = words[0] + " " + words[1]
lines = Path(name).read_text().splitlines()
atoms = lines[2 : 2 + int(lines[0])]
if "perturb" in words:
    atoms[0] = "O 0 0 0.1"
stem = name[:-4]
first = "%chk=" + stem + "\\n#p HF/Gen\\n# SP\\n\\nStart\\n\\n" + state + "\\n"
first += "\\n".join(atoms) + "\\n\\nH O 0\\nS 1 1.0\\n 1.0 1.0\\n****\\n\\n"
if "checkpoint" in words:  # D274: the SP reads the geometry and guess from a checkpoint
    first = "%chk=" + stem + "\\n#p HF/Gen\\n# SP Geom=Check Guess=Read\\n\\nStart\\n\\n"
    first += state + "\\n\\nH O 0\\nS 1 1.0\\n 1.0 1.0\\n****\\n\\n"
steps = [first]
optimize = "Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)"
jobs = ["SP", "Stable=(Opt,RRHF)", optimize if "TS" in words else "Opt=Tight", "Freq"]
if "SP" in words:  # D272f: a single point and its stability check; "moving" adds a Freq
    jobs = ["Stable=(Opt,RRHF)"] + (["Freq"] if "moving" in words else [])
for job in jobs:
    steps.append(
        "%chk=" + stem + "\\n#p B3LYP/ChkBasis\\n# Geom=Check Guess=Read\\n# " + job
        + "\\n\\nContinue\\n\\n" + state + "\\n\\n"
    )
Path(stem + ".inp").write_text("--Link1--\\n".join(steps))
"""


def checkpoint_ts_input(stem: str) -> str:
    steps = []
    for route in ("Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)", "Freq"):
        steps.append(
            f"%chk={stem}\n#p B3LYP/ChkBasis Geom=Check Guess=Read\n# {route}"
            "\n\nLocal TS pilot\n\n0 1\n\n"
        )
    return "--Link1--\n".join(steps)


def main(args: list[str]) -> None:
    operation, mode, *fields = args
    if operation == "prepare":
        jd, geometry, flag = fields
        assert flag == "nosub" and Path(jd).is_absolute()
        if mode == "missing":
            return
        path = Path(geometry)
        atoms = path.read_text("ascii").splitlines()[2:]
        if mode == "wrong-geometry":
            atoms = ["He 0 0 0"]
        route = Path(jd).read_text("ascii").strip()
        if route == "linked-minimum":
            contents = linked_minimum_input(path.stem, atoms)
        elif route == "checkpoint-ts":
            contents = checkpoint_ts_input(path.stem)
        else:
            contents = (
                f"%chk={path.stem}\n{route}\n\nLocal pilot\n\n0 1\n" + "\n".join(atoms) + "\n\n"
            )
        path.with_suffix(".inp").write_text(contents, encoding="ascii")
        return
    inp, n, nodes, c, cores, t, hours = fields
    assert operation == "submit" and (n, nodes, c, t) == ("-n", "1", "-c", "-t")
    assert Path(inp).is_file()
    with Path("scheduler-calls.txt").open("a", encoding="ascii") as stream:
        stream.write(f"{inp} {nodes} {cores} {hours}\n")
    if mode in {"reject", "conflicting-receipt"}:
        print("sbatch: error: Batch job submission failed: Invalid allocation", file=sys.stderr)
        if mode == "conflicting-receipt":
            print("Submitted batch job 123")
        return  # matches the outer wrapper's zero exit
    job_id = int(Path.cwd().parent.name[:12], 16)
    name = Path(inp).stem
    text = Path(inp).read_text(encoding="ascii")
    if text == checkpoint_ts_input(name):
        assert Path(name + ".fchk.gz").is_file()
    Path(name + ".log").write_text(
        f"Starting job {job_id} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        f"JobName: {name}\n",
        encoding="ascii",
    )
    if mode == "ok" and name == "water":
        freeze = re.search(r"^B (\d+) (\d+) F$", text, re.M)
        if freeze:
            rows = text.split("\n\n")[2].splitlines()[1:]
            fixture_water = [xyz.Atom(symbol, x, y, z) for symbol, _, x, y, z in WATER]
            if xyz.parse_xyz("\n".join(rows)) == fixture_water:
                write_completed_preopt(
                    Path.cwd(), name, str(job_id), [int(i) for i in freeze.groups()]
                )
    if mode != "lost-receipt":
        print(f"Submitted batch job {job_id}")


if __name__ == "__main__":
    main(sys.argv[1:])
