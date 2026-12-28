"""Who updates the platform's dependencies, and which updates merge themselves (PT-383).

renovate.json5 decides which PRs Renovate opens; dependabot-auto-merge.yml decides which of
them merge on a green ci. That workflow merges with GITHUB_TOKEN, whose merge starts no
workflow. A merge by Renovate's own token does: an action bump in gke-e2e.yml, eks-e2e.yml or
cloud-run.yml would start a paid cloud run with nobody watching.
"""

import fnmatch
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
GITHUB = ROOT / ".github"
WORKFLOW = yaml.safe_load((GITHUB / "workflows/dependabot-auto-merge.yml").read_text())
JOB = WORKFLOW["jobs"]["auto-merge"]


def _json5(text: str) -> dict[str, Any]:
    """renovate.json5 without its comments is YAML: bare keys, single quotes, last commas."""
    loaded: dict[str, Any] = yaml.safe_load(re.sub(r"(?m)(^|\s)//.*$", "", text))
    return loaded


RENOVATE = _json5((GITHUB / "renovate.json5").read_text())

MATCHERS = {
    "matchManagers": "manager",
    "matchFileNames": "file",
    "matchDepTypes": "dep_type",
    "matchUpdateTypes": "update",
    "matchPackageNames": "package",
}


def _one(value: str, pattern: str) -> bool:
    if pattern.startswith("!"):
        return not fnmatch.fnmatch(value, pattern[1:])
    return fnmatch.fnmatch(value, pattern)


def _config(**update: str) -> dict[str, Any]:
    """What Renovate's config says of one update: packageRules in order, the last one wins."""
    found = {k: v for k, v in RENOVATE.items() if k != "packageRules"}
    for rule in RENOVATE["packageRules"]:
        matchers = {k: v for k, v in rule.items() if k.startswith("match")}
        assert matchers.keys() <= MATCHERS.keys(), f"teach this test {matchers.keys()}"
        if all(
            any(_one(update.get(MATCHERS[k], ""), p) for p in patterns)
            for k, patterns in matchers.items()
        ):
            found |= {k: v for k, v in rule.items() if k not in matchers}
    return found


CI = ".github/workflows/ci.yml"
ACTION = {"manager": "github-actions", "dep_type": "action", "package": "actions/checkout"}
UV = {"manager": "pep621", "dep_type": "dependency-groups", "package": "ruff"}
DOCKER = {"manager": "dockerfile", "dep_type": "stage", "package": "python"}
DOCKERFILE = "tools/servicemonitor/Dockerfile"
# Each kind of file Dependabot updated, the ones that start a paid cloud run included.
DEPENDABOTS = [
    *(
        ACTION | {"file": f}
        for f in (
            CI,
            ".github/workflows/gke-e2e.yml",
            ".github/workflows/eks-e2e.yml",
            ".github/workflows/cloud-run.yml",
            ".github/actions/setup-gke/action.yml",
            ".github/actions/setup-eks/action.yml",
        )
    ),
    UV | {"file": "pyproject.toml"},
    UV | {"file": "tools/servicemonitor/pyproject.toml"},
    DOCKER | {"file": DOCKERFILE},
]
UPDATES = ["major", "minor", "patch", "digest", "pin", "pinDigest", "replacement"]


def _slug(update: dict[str, Any]) -> str | None:
    """The branch Renovate gives a group: `renovate/` and the group's name, slugified."""
    name = update.get("groupName")
    return f"renovate/{name.lower().replace(' ', '-')}" if name else None


def _merged_by_the_workflow() -> list[str]:
    found = re.search(r"fromJSON\('(\[[^']+\])'\), github\.event\.pull_request\.head\.ref", MERGES)
    assert found, f"no list of branches in {MERGES}"
    branches: list[str] = json.loads(found[1])
    return branches


MERGES = JOB["env"].get("MERGES", "")


def _step(name: str) -> dict[str, Any]:
    steps: list[dict[str, Any]] = [s for s in JOB["steps"] if s.get("name", "").startswith(name)]
    assert len(steps) == 1, f"no one step {name}"
    return steps[0]


def test_renovate_updates_what_dependabot_did() -> None:
    assert {"github-actions", "pep621", "dockerfile"} <= set(RENOVATE["enabledManagers"])


@pytest.mark.parametrize("update", UPDATES)
@pytest.mark.parametrize("dep", DEPENDABOTS, ids=lambda d: d["file"])
def test_renovate_never_merges_them_itself(dep: dict[str, str], update: str) -> None:
    """Its token's merge starts push workflows: a paid cloud run for some of these files."""
    assert not _config(**dep, update=update).get("automerge", False)


@pytest.mark.parametrize("update", ["minor", "patch", "digest"])
@pytest.mark.parametrize("dep", DEPENDABOTS, ids=lambda d: d["file"])
def test_a_release_is_a_week_old_before_its_pr(dep: dict[str, str], update: str) -> None:
    """timestamp-required: a release whose age nothing says is held, not let through, as what
    comes next merges on a green ci with no review."""
    config = _config(**dep, update=update)
    assert config["minimumReleaseAge"] == "7 days"
    assert config["minimumReleaseAgeBehaviour"] == "timestamp-required"
    assert config["internalChecksFilter"] == "strict"


def test_only_minor_patch_and_base_digest_updates_reach_a_branch_that_merges() -> None:
    """The workflow tells a major by the PR's branch, whose name only renovate.json5 writes;
    the PR's title and body hold text from the package's own release notes. An action's digest
    alone moves when someone repoints a released tag (tj-actions, March 2025): a person looks."""
    merging = {
        (dep["manager"], update)
        for dep in DEPENDABOTS
        for update in UPDATES
        if _slug(_config(**dep, update=update)) in _merged_by_the_workflow()
    }
    assert merging == {
        ("github-actions", "minor"),
        ("github-actions", "patch"),
        ("pep621", "minor"),
        ("pep621", "patch"),
        ("dockerfile", "digest"),
    }


def test_no_other_update_shares_those_branches() -> None:
    """ci.yml, terraform-plan.yml and cloud-run.yml hold action pins and upstream tool
    versions: the tools' PR never merges itself."""
    upstream = [
        {"manager": "custom.regex", "file": "deploy/argocd/platform/values.yaml"},
        {"manager": "custom.regex", "file": CI},
        {"manager": "custom.regex", "file": ".github/workflows/cloud-run.yml"},
        {"manager": "terraform", "file": "infra/gcp/gke/versions.tf"},
        {"manager": "tflint-plugin", "file": "infra/gcp/gke/.tflint.hcl"},
    ]
    for dep in upstream:
        config = _config(**dep, update="minor")
        assert _slug(config) == "renovate/upstream-minor-and-patch"
        assert not config.get("automerge", False)
        assert config["minimumReleaseAge"] == "7 days"
    branches = _merged_by_the_workflow()
    assert "renovate/upstream-minor-and-patch" not in branches
    groups = [_slug(rule) for rule in RENOVATE["packageRules"] if "groupName" in rule]
    assert sorted(b for b in groups if b in branches) == sorted(branches)  # one rule each


def test_a_major_waits_on_the_dashboard() -> None:
    for dep in DEPENDABOTS:
        assert _config(**dep, update="major")["dependencyDashboardApproval"]


def test_uv_moves_the_lock_to_the_release_that_was_checked() -> None:
    """`update-lockfile` runs `uv lock --upgrade-package ruff==<the version looked up>`. Under
    `bump` it names no version, so uv takes the newest, a day old or not; under the default an
    update inside a `>=` range is dropped, and the root's are all such ranges."""
    for file in ("pyproject.toml", "tools/servicemonitor/pyproject.toml"):
        assert _config(**UV, file=file, update="minor")["rangeStrategy"] == "update-lockfile"


@pytest.mark.parametrize(
    "dep",
    [
        {"manager": "pep621", "dep_type": "requires-python", "file": "pyproject.toml"},
        {"manager": "github-actions", "dep_type": "uses-with", "file": CI, "package": "helm"},
        {"manager": "github-actions", "dep_type": "service", "file": CI, "package": "registry"},
    ],
    ids=lambda d: d["dep_type"],
)
def test_renovate_leaves_what_dependabot_never_touched(dep: dict[str, str]) -> None:
    assert _config(**dep, update="minor")["enabled"] is False


def test_the_apps_chart_pins_merge_as_before() -> None:
    def pin(env: str, update: str) -> bool:
        file = f"apps/shortly/envs/{env}.yaml"
        config = _config(manager="custom.regex", file=file, dep_type=env, update=update)
        assert "groupName" not in config
        assert "minimumReleaseAge" not in config
        merges: bool = config["automerge"]
        return merges

    assert [pin(env, "minor") for env in ("staging", "ops", "prod")] == [True, True, False]
    assert not any(pin(env, "major") for env in ("staging", "ops", "prod"))


def test_the_workflow_merges_as_github_token_the_push_it_checked() -> None:
    assert JOB["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"  # noqa: S105 (an expression)
    on = _step("Turn on auto-merge")
    assert "env.MERGES == 'true'" in on["if"]
    assert "steps.diff.outputs.added == '0'" in on["if"]
    assert "GH_TOKEN" not in on.get("env", {})
    # A push during this run: gh refuses, and that push's own run decides.
    assert '--match-head-commit "$HEAD_SHA"' in on["run"]
    assert on["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"


def test_auto_merge_is_off_until_a_push_is_checked() -> None:
    """An earlier push may have turned it on, and this one may add a package. Off comes first
    and on last, so a step that fails in between leaves it off."""
    names = [s.get("name", "") for s in JOB["steps"]]
    assert names[0].startswith("Turn off auto-merge")
    assert names[-1].startswith("Turn on auto-merge")
    assert _step("Turn off auto-merge")["if"] == "env.MERGES == 'true'"


def test_dependabot_opens_no_second_pr() -> None:
    """Until its config goes, Renovate alone opens PRs for what both know."""
    config = yaml.safe_load((GITHUB / "dependabot.yaml").read_text())
    assert [u["open-pull-requests-limit"] for u in config["updates"]] == [0, 0, 0]
