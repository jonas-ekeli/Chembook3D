"""T-PANEL-24 (D294): the Claude panel's help skills, cut from the docs and copied into the
panel's working folder."""

import json
import re

from chembook3d import claude_panel
from scripts import make_skills

APP = "http://127.0.0.1:1"


def _frontmatter(text):
    head = text.split("---\n")[1]
    return dict(line.split(": ", 1) for line in head.strip().splitlines())


def test_the_skills_match_the_docs():
    """The committed skills are what `scripts/make_skills.py` makes from the docs now, so a
    change to a section they copy shows here until the script is run again."""
    texts = make_skills.rendered()
    shipped = {p.parent.name for p in claude_panel.SKILLS.glob("*/SKILL.md")}
    assert shipped == set(texts), "run: uv run python scripts/make_skills.py"
    for name, text in texts.items():
        on_disk = (claude_panel.SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
        assert on_disk == text, f"{name} is out of date: run uv run python scripts/make_skills.py"


def test_each_skill_is_one_readable_file():
    """The panel has no tool that reads files, so a skill is its SKILL.md alone: a name that
    matches its folder, a description Claude Code can list, absolute links, no pictures and
    no inline shell command."""
    for skill in make_skills.SKILLS:
        text = make_skills.render(skill)
        fields = _frontmatter(text)
        assert fields["name"] == skill.name and re.fullmatch(r"[a-z0-9-]{1,64}", skill.name)
        assert json.loads(fields["description"]) == skill.description
        assert 100 < len(skill.description) <= 1024 and "<" not in skill.description
        assert "](#" not in text and "](docs/" not in text and "](spec/" not in text
        assert "![" not in text and "!`" not in text
        assert len(text) < 20_000  # loaded whole when asked: keep each one short
        assert "never\nadd a step it does not have" in text or "never add a step" in text


def test_the_topics_go_to_the_right_skill():
    texts = make_skills.rendered()
    assert "install-mace --accept-licence" in texts["install-local-methods"]
    assert "saga.sigma2.no" in texts["connect-to-hpc"]
    assert "enroll-builder" not in texts["connect-to-hpc"]  # the helper is a skill of its own
    helper = texts["saga-helper"]
    for command in ("init", "--switch", "enroll-jobs", "enroll-builder", "set-resources"):
        assert command in helper
    assert "set-budget 4 4000" in helper
    setup = texts["chembook-setup-and-sharing"]
    assert "uv run chembook3d shortcut" in setup and "submit_job_g16" not in setup
    assert "\n## Merge a playground into its original" not in texts["using-chembook"]
    assert "### Merge a playground into its original" in texts["using-chembook"]
    assert "Work on its own" in texts["chembook-claude-panel"]
    # D295: what the docs explain beyond the user guide's how-to
    energies = texts["chembook-energies-and-checks"]
    assert "G(SP // opt)" in energies and "W-IMAG-TS" in energies and "## Limits" in energies
    assert "mermaid" not in energies and "<table>" not in energies and "<img" not in energies
    trouble = texts["chembook-troubleshooting"]
    assert "launcher.log" in trouble and "refused the login" in trouble
    assert "**Log out after**" in texts["chembook-settings"]


def test_the_panel_gets_the_skills(tmp_path, monkeypatch):
    """Every start writes the skills into `.claude/skills/`, over what was there, removes one
    the app no longer ships and leaves other folders alone; the settings turn off skills'
    shell commands and Claude Code's bundled skills, and the guide names each skill."""
    monkeypatch.setattr(claude_panel, "workspace", lambda folder: tmp_path / "panel")
    skills = tmp_path / "panel" / ".claude" / "skills"
    (skills / "old-help").mkdir(parents=True)
    (skills / "old-help" / "SKILL.md").write_text("old", encoding="utf-8")
    (skills / "his-own").mkdir()
    (skills / claude_panel.SKILLS_WRITTEN).write_text('["old-help", "saga-helper"]')
    (skills / "saga-helper").mkdir()
    (skills / "saga-helper" / "SKILL.md").write_text("stale", encoding="utf-8")
    work = claude_panel.prepare(tmp_path / "inv", "RuCAAC", APP)
    names = {skill.name for skill in make_skills.SKILLS}
    assert {p.name for p in skills.iterdir() if p.is_dir()} == names | {"his-own"}
    for name in names:
        written = (skills / name / "SKILL.md").read_text(encoding="utf-8")
        assert written == (claude_panel.SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    assert json.loads((skills / claude_panel.SKILLS_WRITTEN).read_text()) == sorted(names)
    settings = json.loads((work / claude_panel.SETTINGS_NAME).read_text("utf-8"))
    assert settings["disableSkillShellExecution"] is True
    assert settings["disableBundledSkills"] is True
    guide = (work / "CLAUDE.md").read_text("utf-8")
    assert all(f"`{name}`" in guide for name in names)
    # Skill only loads a skill's text; it gives no shell and reads no other file.
    assert "Skill" in claude_panel.PANEL_TOOLS
    assert "Skill" in claude_panel.command("/usr/bin/claude", resume=False)


def test_only_the_person_starts_the_build_mechanism_playbook():
    text = (claude_panel.COMMANDS / "build-mechanism.md").read_text(encoding="utf-8")
    head = text.split("---\n")[1]
    assert "disable-model-invocation: true" in head.splitlines()
