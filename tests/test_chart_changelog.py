"""scripts/check-chart-changelog.py (PT-310): a pull request that changes the service chart's
templates, values.yaml or values.schema.json goes red unless charts/service/CHANGELOG.md gains
a line in an unreleased section, or the PR says `CHANGELOG: none` or carries the
`changelog-none` label. Checked on a throwaway repo, as CI sees a pull request (a merge commit
whose first parent is main).
"""

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check-chart-changelog.py"
CHART = "charts/service"
LOG = f"{CHART}/CHANGELOG.md"
BASE_LOG = "# Changelog\n\nWhat changed in the service chart.\n\n## 1.0.0\n\n- First release.\n"

Change = Callable[[Path], None]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _append(repo: Path, rel: str, text: str) -> None:
    _write(repo, rel, (repo / rel).read_text() + text)


def _template(repo: Path) -> None:
    _append(repo, f"{CHART}/templates/deployment.yaml", "# changed\n")


def _values(repo: Path) -> None:
    _append(repo, f"{CHART}/values.yaml", "# changed\n")


def _schema(repo: Path) -> None:
    _write(repo, f"{CHART}/values.schema.json", '{"type": "object", "title": "x"}\n')


def _chart_tests(repo: Path) -> None:
    _append(repo, f"{CHART}/tests/x.yaml", "# changed\n")


def _log(text: str) -> Change:
    return lambda repo: _append(repo, LOG, text)


def _run(
    tmp_path: Path,
    *changes: Change,
    event: str = "pull_request",
    body: str = "",
    labels: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run the check on main plus a `pr` branch applying changes, merged with --no-ff."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, f"{CHART}/templates/deployment.yaml", "kind: Deployment\n")
    _write(repo, f"{CHART}/values.yaml", "replicas: 1\n")
    _write(repo, f"{CHART}/values.schema.json", '{"type": "object"}\n')
    _write(repo, f"{CHART}/tests/x.yaml", "suite: x\n")
    _write(repo, LOG, BASE_LOG)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "main")
    _git(repo, "checkout", "-q", "-b", "pr")
    for change in changes:
        change(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    env = os.environ | {"GITHUB_EVENT_NAME": event, "PR_BODY": body, "PR_LABELS": labels}
    return subprocess.run(
        ["python3", str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True
    )


@pytest.mark.parametrize(
    "change", [_template, _values, _schema], ids=["template", "values", "schema"]
)
def test_chart_change_without_changelog_is_red(tmp_path: Path, change: Change) -> None:
    result = _run(tmp_path, change)
    assert result.returncode == 1, result.stdout + result.stderr
    error = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    assert error
    assert LOG in error[0]


@pytest.mark.parametrize(
    "section", ["\n## Unreleased\n\n- Pods get a probe.\n", "\n## 1.1.0\n\n- Pods get a probe.\n"]
)
def test_line_in_unreleased_or_new_version_section_is_green(tmp_path: Path, section: str) -> None:
    result = _run(tmp_path, _template, _log(section))
    assert result.returncode == 0, result.stdout + result.stderr


def test_line_added_to_a_released_section_is_red(tmp_path: Path) -> None:
    result = _run(tmp_path, _template, _log("- Pods get a probe.\n"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert LOG in result.stdout


def test_heading_alone_is_red(tmp_path: Path) -> None:
    result = _run(tmp_path, _template, _log("\n## Unreleased\n"))
    assert result.returncode == 1, result.stdout + result.stderr


def test_change_outside_templates_values_and_schema_needs_no_changelog(tmp_path: Path) -> None:
    result = _run(tmp_path, _chart_tests)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("body", "labels"),
    [
        ("Tidy.\n\nCHANGELOG: none\n", ""),
        ("changelog: none (comment only)\n", ""),
        ("", "bug\nchangelog-none\nchart"),
    ],
    ids=["body", "body-with-comment", "label"],
)
def test_opt_out_is_green(tmp_path: Path, body: str, labels: str) -> None:
    result = _run(tmp_path, _template, body=body, labels=labels)
    assert result.returncode == 0, result.stdout + result.stderr


def test_other_labels_and_body_do_not_opt_out(tmp_path: Path) -> None:
    result = _run(tmp_path, _template, body="Changes the chart.\n", labels="bug\nchart")
    assert result.returncode == 1, result.stdout + result.stderr


def test_push_event_is_not_checked(tmp_path: Path) -> None:
    result = _run(tmp_path, _template, event="push")
    assert result.returncode == 0, result.stdout + result.stderr
