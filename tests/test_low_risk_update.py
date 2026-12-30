"""scripts/low-risk-update.py (PT-422): which of an app repo's Dependabot PRs may merge
themselves, checked on a throwaway repo as CI sees a pull request (a merge commit whose first
parent is main), and the workflow that acts on it.
"""

import datetime as dt
import os
import runpy
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/low-risk-update.py"
BOT = "dependabot[bot]\tweb-flow\ttrue\n"
OLD = "2026-01-05T00:00:00Z"
NEW = (dt.datetime.now(dt.UTC) - dt.timedelta(days=2)).isoformat()


def _package(name: str, version: str, needs: str = "", at: str = OLD) -> str:
    deps = ", ".join(f'{{ name = "{n}" }}' for n in needs.split())
    return (
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        f'source = {{ registry = "https://pypi.org/simple" }}\ndependencies = [{deps}]\n'
        f'wheels = [{{ url = "u", upload-time = "{at}" }}]\n'
    )


def _uv(at: str = OLD, extra: str = "", web_needs: str = "core", **versions: str) -> str:
    """An app that runs on web (which needs core), with a dev tool, lint (which needs rt)."""
    v = {"web": "1.0.0", "core": "2.3.0", "lint": "0.5.0", "rt": "0.16.0"} | versions
    return (
        'version = 1\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n'
        'source = { virtual = "." }\ndependencies = [{ name = "web" }]\n'
        '\n[package.dev-dependencies]\ndev = [{ name = "lint" }]\n'
        + _package("web", v["web"], web_needs, at)
        + _package("core", v["core"], "", at)
        + _package("lint", v["lint"], "rt", at)
        + _package("rt", v["rt"], "", at)
        + extra
    )


def _cargo(source: str = "registry+x", checksum: str = "a", **versions: str) -> str:
    rest = f'source = "{source}"\nchecksum = "{checksum}"\n'
    return "version = 4\n" + "".join(
        f'\n[[package]]\nname = "{n}"\nversion = "{v}"\n{rest}' for n, v in versions.items()
    )


def _docker(tag: str, digest: str, uv: str = "c") -> str:
    copy = f"COPY --from=uv:0.13.1@sha256:{uv * 64} /uv /bin/"
    return f"FROM python:{tag}@sha256:{digest * 64} AS builder\n{copy}\n"


def _ci(sha: str, version: str) -> str:
    return f"jobs:\n  a:\n    steps:\n      - uses: astral-sh/setup-uv@{sha * 40} # v{version}\n"


def _pyproject(web: str, version: str = "0.1.0") -> str:
    return (
        f'[project]\nname = "app"\nversion = "{version}"\ndependencies = ["web=={web}"]\n'
        '\n[dependency-groups]\ndev = ["lint"]\n'
    )


UV, TOML = "apps/app/uv.lock", "apps/app/pyproject.toml"
CARGO, DOCKER = "apps/app/Cargo.lock", "apps/app/Dockerfile"
CI = ".github/workflows/ci.yml"
MAIN = {
    UV: _uv(),
    TOML: _pyproject("1.0.0"),
    CARGO: _cargo(tokio="1.54.2", uuid="1.29.3"),
    DOCKER: _docker("3.15", "a"),
    CI: _ci("a", "10.4.0"),
    "apps/app/pom.xml": "<version>1</version>\n",
}


def _judge(repo: Path, files: dict[str, str], commits: str = BOT) -> tuple[bool, str]:
    """Merge a branch with these files into main as CI does, and run the script there."""

    def git(*args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "-C", str(repo), *who, *args], check=True, capture_output=True)

    def write(contents: dict[str, str]) -> None:
        for path, text in contents.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        git("add", "-A")

    git("init", "-q", "-b", "main")
    write(MAIN)
    git("commit", "-qm", "main")
    git("switch", "-qc", "bump")
    write(files)
    git("commit", "-qm", "bump", "--allow-empty")
    git("switch", "-q", "main")
    git("merge", "-q", "--no-ff", "--no-edit", "bump")
    (repo / ".git/commits.tsv").write_text(commits)
    output = repo / ".git/github_output"
    found = subprocess.run(
        [str(SCRIPT), "--commits", ".git/commits.tsv"],
        cwd=repo,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=True,
    )
    return {"merge=true\n": True, "merge=false\n": False}[output.read_text()], found.stdout


@pytest.mark.parametrize(
    "files",
    [
        {DOCKER: _docker("3.15", "b")},
        {UV: _uv(web="1.0.1"), TOML: _pyproject("1.0.1")},
        {UV: _uv(core="2.3.4")},
        {UV: _uv(lint="0.6.0", rt="0.17.0")},
        {CARGO: _cargo(tokio="1.54.3", uuid="1.29.3")},
        {CI: _ci("b", "10.4.2")},
    ],
    ids=["image digest", "patch", "transitive patch", "dev tool minor", "crate patch", "action"],
)
def test_a_low_risk_update_merges_itself(tmp_path: Path, files: dict[str, str]) -> None:
    merges, text = _judge(tmp_path, files)
    assert merges, text


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({UV: _uv(web="1.1.0")}, "`web` 1.0.0 to 1.1.0 is a minor update"),
        ({UV: _uv(core="2.4.0")}, "`core` 2.3.0 to 2.4.0 is a minor update"),
        ({UV: _uv(lint="1.0.0")}, "`lint` 0.5.0 to 1.0.0 is a major update"),
        ({UV: _uv(web="1.0.1rc1")}, "`web` 1.0.0 to 1.0.1rc1 is not an update it can compare"),
        ({UV: _uv(core="2.2.9")}, "`core` 2.3.0 to 2.2.9 is not an update it can compare"),
        ({UV: _uv(extra=_package("evil", "0.1"))}, "`evil` 0.1 is new"),
        ({UV: _uv(web="1.0.1", at=NEW)}, "`web` 1.0.1 isn't known to be a week old"),
        ({UV: _uv(at=NEW)}, "`web` 1.0.0 isn't known to be a week old"),
        ({UV: _uv(web="1.0.1", web_needs="core rt")}, "the app now runs on `rt`"),
        ({UV: _uv().replace("https://pypi.org/simple", "https://evil/simple")}, "another source"),
        ({CARGO: _cargo(tokio="1.54.2", uuid="1.29.3", source="git+x")}, "another source"),
        ({CARGO: _cargo(tokio="1.54.2", uuid="1.29.3", checksum="b")}, "another checksum"),
        ({CARGO: _cargo(tokio="1.55.0", uuid="1.29.3")}, "`tokio` 1.54.2 to 1.55.0 is a minor"),
        ({DOCKER: _docker("3.16", "b")}, "more than a base image's digest"),
        ({DOCKER: _docker("3.15", "a", uv="d")}, "more than a base image's digest"),
        ({CI: _ci("b", "10.5.0")}, "10.4.0 to 10.5.0 isn't a patch update"),
        ({CI: _ci("b", "10.4.0")}, "10.4.0 to 10.4.0 isn't a patch update"),
        ({CI: _ci("a", "10.4.0") + "      - run: true\n"}, "more than the version of an action"),
        ({TOML: _pyproject("1.0.0", "0.2.0")}, "changes more than its dependencies"),
        ({"apps/app/pom.xml": "<version>2</version>\n"}, "no rule reads `apps/app/pom.xml`"),
        ({"platform.lock": "x\n"}, "`platform.lock` is added or deleted"),
        ({}, "it changes no file"),
    ],
)
def test_anything_else_waits_and_says_why(tmp_path: Path, files: dict[str, str], why: str) -> None:
    merges, text = _judge(tmp_path, files)
    assert not merges
    assert why in text


@pytest.mark.parametrize(
    "commits",
    [
        "",
        BOT + "statsguy\tstatsguy\ttrue\n",
        "dependabot[bot]\tweb-flow\tfalse\n",
        "dependabot[bot]\tstatsguy\ttrue\n",
    ],
    ids=["none", "a person's", "unsigned", "amended by a person"],
)
def test_only_dependabots_own_commits_merge_themselves(tmp_path: Path, commits: str) -> None:
    merges, text = _judge(tmp_path, {DOCKER: _docker("3.15", "b")}, commits)
    assert not merges
    assert "a commit that isn't Dependabot's own" in text


WORKFLOW = yaml.safe_load(
    (ROOT / ".github/workflows/reusable-dependency-auto-merge.yml").read_text()
)
JOB = WORKFLOW["jobs"]["auto-merge"]


@pytest.mark.parametrize(
    ("old", "new", "kind"),
    [
        ("1.2.3", "1.2.4", "patch"),
        ("0.17.7", "0.17.8", "patch"),
        ("6.0.12.20261217", "6.0.12.20261226", "patch"),
        ("0.0.36", "0.0.37", "minor"),  # 0.0.x: any release may break
        ("1.9", "1.10", "minor"),
        ("1.2.3", "2.0.0", "major"),
    ],
)
def test_the_level_of_an_update(old: str, new: str, kind: str) -> None:
    assert runpy.run_path(str(SCRIPT))["level"](old, new) == kind


def test_the_rule_is_mains_not_the_prs() -> None:
    """platform.lock says which rule judges the PR, so a push to its branch can't pick one."""
    lock = next(s for s in JOB["steps"] if s.get("id") == "platform")
    assert "git show HEAD^1:platform.lock" in lock["run"]


def test_the_workflow_acts_on_dependabots_prs_alone() -> None:
    assert "github.event.pull_request.user.login == 'dependabot[bot]'" in JOB["if"]
    assert "github.event.pull_request.head.repo.full_name == github.repository" in JOB["if"]


def test_auto_merge_is_off_until_the_push_is_checked() -> None:
    """Off comes first and on last, so a step that fails in between leaves it off."""
    first, last = JOB["steps"][0], JOB["steps"][-1]
    assert first["name"].startswith("Turn off auto-merge")
    assert "if" not in first
    assert last["name"] == "Turn on auto-merge"
    assert last["if"] == "steps.risk.outputs.merge == 'true'"
    assert '--match-head-commit "$HEAD_SHA"' in last["run"]


def test_it_merges_as_github_token() -> None:
    """Its merge starts no workflow on main."""
    assert JOB["env"]["GH_TOKEN"] == "${{ github.token }}"  # noqa: S105 (an expression)
    assert not any("GH_TOKEN" in step.get("env", {}) for step in JOB["steps"])
