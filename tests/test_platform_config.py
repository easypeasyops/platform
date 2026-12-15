"""platform.yaml (PT-274): the Atlassian values live there and nowhere else. A copy elsewhere
goes stale, and an adopter would have to hunt it down."""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ATLASSIAN = yaml.safe_load((ROOT / "platform.yaml").read_text())["atlassian"]
# History, not configuration: what was true when it was written. Holds no copy today;
# a radar entry may quote the site later.
HISTORY = ("docs/radar/",)
# Page links built from one prefix: still links to pages, in an image of its own.
PAGE_PREFIX = ("tools/servicemonitor/app/templates/learn.html",)
INJECTION = '!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`'


def tracked() -> dict[str, str]:
    names = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, text=True
    ).stdout.split("\0")
    files = {}
    for name in names:
        path = ROOT / name
        if not name or name == "platform.yaml" or name.startswith(HISTORY) or not path.is_file():
            continue
        try:
            files[name] = path.read_text()
        except UnicodeDecodeError:
            continue
    return files


def test_platform_yaml_names_the_atlassian_site() -> None:
    assert set(ATLASSIAN) == {"site", "cloudId", "project", "board", "space", "spaceId"}
    assert ATLASSIAN["site"].endswith(".atlassian.net")
    assert re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", ATLASSIAN["cloudId"])


def test_no_other_file_copies_the_cloud_id() -> None:
    copies = [name for name, text in tracked().items() if ATLASSIAN["cloudId"] in text]
    assert copies == [], "read the cloudId from platform.yaml instead"


def test_the_site_appears_elsewhere_only_in_links_to_a_page() -> None:
    """A link to one PLAT page stays a full URL (the ticket's "not in scope"); any other
    mention of the site is a copy."""
    site = re.escape(ATLASSIAN["site"])
    page = re.compile(rf"https://{site}/wiki/spaces/\w+/pages/\d+")
    copies = [
        name
        for name, text in tracked().items()
        if name not in PAGE_PREFIX and re.search(site, page.sub("", text))
    ]
    assert copies == [], "read the site from platform.yaml instead"


def test_a_skill_that_names_the_values_loads_them() -> None:
    """The values reach a skill as it loads, through a command Claude Code runs without
    asking (a pipe or sed would be left for the model to run)."""
    skills = sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
    users = [s for s in skills if "`atlassian." in s.read_text()]
    assert users, "no skill names atlassian.*: the test lost its subject"
    for skill in users:
        assert INJECTION in skill.read_text(), skill.parent.name


OWNER = yaml.safe_load((ROOT / "platform.yaml").read_text())["owner"]
# What the model or a script reads as instructions: these name the owner by role (PT-277).
NAMES_THE_OWNER = (".claude/skills/", ".claude/agents/", ".claude/hooks/", "scripts/")


def test_platform_yaml_names_the_owner() -> None:
    assert set(OWNER) == {"name", "github", "jiraAccountId"}
    assert re.fullmatch(r"\d+:[0-9a-f-]{36}", OWNER["jiraAccountId"])


def test_no_skill_agent_hook_or_script_names_the_owner_literally() -> None:
    literal = re.compile(
        "|".join(rf"\b{re.escape(str(v))}\b" for v in OWNER.values()), re.IGNORECASE
    )
    copies = [
        name
        for name, text in tracked().items()
        if name.startswith(NAMES_THE_OWNER) and literal.search(text)
    ]
    assert copies == [], 'say "the owner" and read owner.* from platform.yaml instead'


def test_a_skill_that_names_the_owner_loads_platform_yaml() -> None:
    skills = sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
    users = [s for s in skills if re.search(r"\bthe owner\b", s.read_text(), re.IGNORECASE)]
    assert users, "no skill names the owner: the test lost its subject"
    for skill in users:
        assert INJECTION in skill.read_text(), skill.parent.name


def test_a_skill_renders_a_fake_owner(tmp_path: Path) -> None:
    """The injection reads the platform.yaml of the checkout the skill runs in, so an adopter's
    file names their owner."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "platform.yaml").write_text("owner:\n  name: Ada\n")
    command = INJECTION.removeprefix("!`").removesuffix("`")
    out = subprocess.run(
        ["sh", "-c", command], cwd=tmp_path, capture_output=True, check=True, text=True
    ).stdout
    assert "name: Ada" in out
