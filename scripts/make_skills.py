"""Write the Claude panel's help skills (D294) from the README and the user guide.

Each skill is one `SKILL.md` under `src/chembook3d/assets/skills/<name>/`, which
`claude_panel.prepare` copies into the panel's `.claude/skills/`. Claude Code lists only a
skill's name and description; its text is read when a question needs it, so the always-loaded
guide stays short. The text is cut from the documentation, never written here, so the skills say
what the guide says: after a change to a section named below, run

    uv run python scripts/make_skills.py

and commit the result (`tests/test_skills.py` fails while they differ). The panel has no tool
that reads files, so a skill is a single file with every link made absolute.
"""

import json
import posixpath
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "src" / "chembook3d" / "assets" / "skills"
BLOB = "https://github.com/jonas-ekeli/Chembook3D/blob/main/"
GUIDE = "docs/user-guide.md"
README = "README.md"
SAGA_JOBS = "Claude's jobs on Saga (optional)"
HELPER = "Install or update the Saga helper"
BUILDER = "Your own input builder for Claude's Saga jobs"
BUDGET = "Job settings and budget for Claude's Saga jobs"


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    # What the panel's Claude must keep in mind for this topic, beyond the common note.
    note: str
    # (file, heading) pairs; each section runs to the next heading of its level or above, so
    # it takes its subsections along, except those headed by a title in `skip`.
    sections: tuple[tuple[str, str], ...]
    skip: tuple[str, ...] = ()


COMMON = """\
The text below is Chembook3D's own documentation (README and user guide), copied by
`scripts/make_skills.py`. It is written to the person: "you" is the person, and "Claude" is you.
Answer from it, in a few sentences, with its exact button names, menu paths and commands; never
add a step it does not have. Give the link to the section you used. If it does not answer the
question, say so and point to the [user guide]({guide}).
"""

SKILLS = (
    Skill(
        name="using-chembook",
        description=(
            "How to do things in the Chembook3D app: the canvas, outline and inspector, nodes, "
            "edges, steps, branches and groups, energy profiles and the table, analyses "
            "(energetic span, selectivity, buried volume), the 3D view and step movie, and "
            "playgrounds (make, merge, undo a merge). Use when the person asks how to do "
            "something in the app, or where a button or setting is."
        ),
        note=(
            "You can do much of this for the person with the notebook tools; when they ask "
            "how to do it themselves, answer from this text."
        ),
        sections=(
            (GUIDE, "Find your way around"),
            (GUIDE, "Build the mechanism"),
            (GUIDE, "Energy profiles and the table"),
            (GUIDE, "Analyses"),
            (GUIDE, "Structures in 3D"),
            (GUIDE, "Playgrounds: try things in a copy"),
        ),
    ),
    Skill(
        name="chembook-setup-and-sharing",
        description=(
            "Installing, starting, updating and stopping Chembook3D itself (Git, uv, Node.js, "
            "Windows, Linux, WSL, the desktop shortcut and launcher, demo investigations), "
            "syncing investigations between computers through GitHub, and the read-only HTML "
            "copy. Use when the person asks how to install, start, update or share the app or "
            "an investigation."
        ),
        note=(
            "You cannot run commands, install anything, sync or shut the app down: give the "
            "person the commands and steps to do themselves."
        ),
        sections=(
            (README, "Install the tools"),
            (README, "Run it"),
            (GUIDE, "Sync investigations between computers"),
            (GUIDE, "Share a read-only copy"),
        ),
        skip=(SAGA_JOBS,),
    ),
    Skill(
        name="install-local-methods",
        description=(
            "Installing and using the calculation methods on this computer: the local tools "
            "(Psi4, tblite/GFN2-xTB, geomeTRIC), g-xTB, MACE-OMOL-0 and local DFT (B97-3c, "
            "r2SCAN-3c, PBE, ONIOM), where they install and how long it takes, Refine "
            "geometry, TS guess, single points and Local jobs. Use when the person asks how to "
            "install, set up or run a method locally."
        ),
        note=(
            "You cannot install the tools: the person does, in Settings, Local calculations. "
            "`get_local_tools` tells you what is installed on this computer."
        ),
        sections=((GUIDE, "Calculations on this computer"),),
    ),
    Skill(
        name="connect-to-hpc",
        description=(
            "Connecting Chembook3D to Saga or another SSH cluster (HPC): logging in with the "
            "password and one-time code, the host key, staying logged in, adding a cluster, "
            "importing and sending files, X11 windows, Inspect, joining scans, and letting "
            "Claude read or write files there. Use when the person asks how to connect to "
            "Saga or an HPC, or how to work with files on it."
        ),
        note=(
            "You cannot log in to a server or type in its terminal: the person logs in in the "
            "HPC tab. Setting up Claude's own Saga jobs is the `saga-helper` skill."
        ),
        sections=((GUIDE, "Saga and other SSH servers"),),
        skip=(HELPER, BUILDER, BUDGET),
    ),
    Skill(
        name="saga-helper",
        description=(
            "Installing, updating and using Chembook3D's Saga helper (saga_prepare.py) for "
            "Claude's Gaussian node jobs: what must be on Saga, init and the work folder, "
            "switching folders, enroll-jobs, enroll-builder and AutoCompChem, set-resources "
            "(nodes, cores, wall time) and set-budget. Use when the person asks how to set up, "
            "update or change Claude's jobs on Saga."
        ),
        note=(
            "Only the person runs these commands, in their own Saga shell: you cannot install "
            "the helper, enroll anything or change the job settings or budget, and you never "
            "write or edit the helper's files. `get_saga_budget` shows the budget and job "
            "settings in force."
        ),
        sections=(
            (README, SAGA_JOBS),
            (GUIDE, HELPER),
            (GUIDE, BUILDER),
            (GUIDE, BUDGET),
        ),
    ),
    Skill(
        name="chembook-claude-panel",
        description=(
            "How Claude in the Chembook3D panel is set up and what the person can turn on: "
            "installing and signing in to Claude Code, what Claude can do in the app, the web "
            "and PDFs, Work on its own and its tick boxes, calculations in the cloud, and the "
            "notebook tools in Claude Code in a terminal or Claude Desktop. Use when the person "
            "asks how Claude in the app works or how to set it up."
        ),
        note="Your own rules in CLAUDE.md come first where they say more than this text.",
        sections=((GUIDE, "Claude in the app"),),
    ),
)

HEADING = re.compile(r"^(#{1,6}) (.+?)\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)")


def headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, text) of each Markdown heading outside code blocks."""
    found, fenced = [], False
    for index, line in enumerate(lines):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (match := HEADING.match(line)):
            found.append((index, len(match.group(1)), match.group(2)))
    return found


def section(source: str, title: str, skip: tuple[str, ...] = ()) -> str:
    """The section of `source` headed `title`, up to the next heading of its level or above,
    without the subsections headed by a title in `skip`, with its headings moved so it starts
    at level 2 and every link made absolute."""
    lines = (ROOT / source).read_text(encoding="utf-8").splitlines()
    marks = headings(lines)
    starts = [(i, level) for i, level, text in marks if text == title]
    if len(starts) != 1:
        raise SystemExit(f"{source}: expected one heading {title!r}, found {len(starts)}")
    start, level = starts[0]
    end = next((i for i, lv, _ in marks if i > start and lv <= level), len(lines))
    dropped: set[int] = set()
    for i, lv, text in marks:
        if start < i < end and text in skip:
            stop = next((j for j, lv2, _ in marks if j > i and lv2 <= lv), len(lines))
            dropped.update(range(i, min(stop, end)))
    shift = level - 2
    out, fenced = [], False
    for index in range(start, end):
        if index in dropped:
            continue
        line = lines[index]
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            if match := HEADING.match(line):
                line = "#" * max(2, len(match.group(1)) - shift) + " " + match.group(2)
            line = IMAGE.sub("", line)
            line = LINK.sub(lambda m: f"[{m.group(1)}]({absolute(source, m.group(2))})", line)
            if not line.strip() and out and not out[-1].strip():
                continue
        out.append(line.rstrip())
    return "\n".join(out).strip() + "\n"


def absolute(source: str, target: str) -> str:
    """A link of `source` as an address that works outside the repository."""
    if re.match(r"^[a-z]+:", target):
        return target
    if target.startswith("#"):
        return BLOB + source + target
    path, _, anchor = target.partition("#")
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    return BLOB + joined + (f"#{anchor}" if anchor else "")


def render(skill: Skill) -> str:
    # A JSON string is a YAML double-quoted scalar, so a colon in the description is safe.
    head = f"---\nname: {skill.name}\ndescription: {json.dumps(skill.description)}\n---\n\n"
    intro = COMMON.format(guide=BLOB + GUIDE) + "\n" + skill.note + "\n"
    body = "\n".join(section(source, title, skill.skip) for source, title in skill.sections)
    return (
        head
        + "<!-- Written by scripts/make_skills.py from the docs; do not edit. -->\n\n"
        + (intro + "\n" + body)
    )


def rendered() -> dict[str, str]:
    """Each skill's SKILL.md text by its name."""
    return {skill.name: render(skill) for skill in SKILLS}


def main() -> int:
    texts = rendered()
    for name, text in texts.items():
        folder = TARGET / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        print(f"{name}: {len(text):,} characters")
    for folder in sorted(p for p in TARGET.iterdir() if p.is_dir() and p.name not in texts):
        print(f"Not a skill any more, remove it: {folder.relative_to(ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
