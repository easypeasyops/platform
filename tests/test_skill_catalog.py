"""scripts/gen_skill_catalog.py and the .claude/catalog.json it writes, which servicemonitor's
Skills tab reads from `main`: a skill or agent changed without regenerating it fails here."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "gen_skill_catalog", ROOT / "scripts/gen_skill_catalog.py"
    )
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gen = _load()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_the_committed_catalog_is_fresh() -> None:
    assert (ROOT / ".claude/catalog.json").read_text() == gen.render(ROOT), (
        "run scripts/gen_skill_catalog.py and commit .claude/catalog.json"
    )


def test_entries_summaries_and_relations(tmp_path: Path) -> None:
    # A folded description with ": " unquoted, which YAML would refuse.
    write(
        tmp_path / ".claude/skills/release/SKILL.md",
        "---\nname: release\nstage: ship\nscope: generic\ndescription: >-\n"
        "  Cut a release: open the PR, then hand off.\n"
        '  Use when he says "release" or "cut 1.0".\n---\n\nThen /pin, never pin-old or release.\n',
    )
    write(
        tmp_path / ".claude/skills/pin/SKILL.md",
        '---\nname: pin\ndescription: Move a pin. Trigger with "pin it".\n---\n\nAlone.\n',
    )
    write(
        tmp_path / ".claude/agents/team/engineer.md",
        '---\nname: engineer\ndescription: "Does the work. Use for tickets."\n---\n\nUses pin.\n',
    )
    assert gen.catalog(tmp_path) == [
        {
            "name": "engineer",
            "kind": "agent",
            "path": ".claude/agents/team/engineer.md",
            "summary": "Does the work.",
            "triggers": [],
            "stage": None,
            "scope": None,
            "uses": ["pin"],
        },
        {
            "name": "pin",
            "kind": "skill",
            "path": ".claude/skills/pin/SKILL.md",
            "summary": "Move a pin.",
            "triggers": ["pin it"],
            "stage": None,
            "scope": None,
            "uses": [],
        },
        {
            "name": "release",
            "kind": "skill",
            "path": ".claude/skills/release/SKILL.md",
            "summary": "Cut a release: open the PR, then hand off.",
            "triggers": ["release", "cut 1.0"],
            "stage": "ship",
            "scope": "generic",
            # Not itself, and not "pin-old": a name counts only whole.
            "uses": ["pin"],
        },
    ]


def test_a_file_without_a_description_is_refused(tmp_path: Path) -> None:
    write(tmp_path / ".claude/skills/x/SKILL.md", "---\nname: x\n---\nbody\n")
    with pytest.raises(ValueError, match="needs a name and a description"):
        gen.catalog(tmp_path)


def test_an_unknown_stage_is_refused(tmp_path: Path) -> None:
    write(
        tmp_path / ".claude/skills/x/SKILL.md",
        "---\nname: x\nstage: deploy\ndescription: X.\n---\n",
    )
    with pytest.raises(ValueError, match="stage 'deploy' is not one of plan, build"):
        gen.catalog(tmp_path)


def test_an_unknown_scope_is_refused(tmp_path: Path) -> None:
    write(
        tmp_path / ".claude/skills/x/SKILL.md",
        "---\nname: x\nscope: shared\ndescription: X.\n---\n",
    )
    with pytest.raises(ValueError, match="scope 'shared' is not one of generic, platform"):
        gen.catalog(tmp_path)


def test_every_skill_and_agent_here_has_a_scope() -> None:
    unscoped = [e["name"] for e in gen.catalog(ROOT) if e["scope"] is None]
    assert unscoped == [], "add scope: generic or scope: platform to its frontmatter"


def test_a_skill_uses_what_its_project_part_names(tmp_path: Path) -> None:
    write(
        tmp_path / ".claude/skills/work/SKILL.md",
        "---\nname: work\ndescription: Work.\n---\n\n"
        '!`cat "$(git rev-parse --show-toplevel)/.claude/project/work.md"`\n',
    )
    write(tmp_path / ".claude/skills/pin/SKILL.md", "---\nname: pin\ndescription: Pin.\n---\n")
    write(tmp_path / ".claude/project/work.md", "Then /pin.\n")
    assert [e["uses"] for e in gen.catalog(tmp_path) if e["name"] == "work"] == [["pin"]]
