"""scripts/terraform-drift.sh (PT-173): terraform-plan.yml's check of one foundation. It exits
as `plan -detailed-exitcode` does, and its `summary` output says what would change, by action
and address and never a value, or that the plan failed. PT-342: its `kind` output says whether
a merge awaits its apply (a push whose commit changed the foundation), the cloud differs from
main, or the plan failed.

`terraform` is a fake on PATH: `plan` exits with the given code, `show -json` prints a plan.
The script runs in the foundation directory of a tiny git repo, whose last commit touches the
given paths.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PLAN = {
    "resource_changes": [
        {"address": "google_project_service.this", "change": {"actions": ["no-op"]}},
        {"address": "data.google_project.this", "change": {"actions": ["read"]}},
        {
            "address": 'aws_budgets_budget.monthly["ops"]',
            "change": {"actions": ["update"], "after": {"limit_amount": "secret-ish"}},
        },
        {"address": "aws_s3_bucket.state", "change": {"actions": ["delete", "create"]}},
    ]
}
SHA = "0123abc"
FOUNDATION = "infra/aws/foundation"
CHANGES = (
    '- update `aws_budgets_budget.monthly["ops"]`\n'
    "- delete/create `aws_s3_bucket.state`\n"
    "EOF_SUMMARY\n"
)
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _repo(root: Path, touched: tuple[str, ...] | None) -> None:
    """A first commit with the foundation's main.tf; then, unless `touched` is None (a single
    commit, no parent), a second one adding each of the paths."""

    def commit(paths: tuple[str, ...], message: str) -> None:
        for path in paths:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(message)
        git = ["git", "-c", "commit.gpgsign=false", "-C", str(root)]
        env = {**os.environ, **GIT_ENV}
        subprocess.run([*git, "add", "-A"], env=env, check=True, capture_output=True)
        subprocess.run([*git, "commit", "-m", message], env=env, check=True, capture_output=True)

    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    commit((f"{FOUNDATION}/main.tf",), "first")
    if touched is not None:
        commit(touched, "second")


def _drift(
    tmp_path: Path,
    plan_exit: int,
    plan: object = PLAN,
    event_name: str = "schedule",
    touched: tuple[str, ...] | None = (f"{FOUNDATION}/budget.tf",),
) -> tuple[int, str]:
    """Runs in the repo's infra/aws/foundation. The default last commit touches it."""
    repo = tmp_path / "repo"
    _repo(repo, touched)
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    terraform = tmp_path / "terraform"
    terraform.write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$1" == plan ]]; then exit {plan_exit}; fi\n'
        f'if [[ "$1" == show ]]; then cat {tmp_path}/plan.json; fi\n'
    )
    terraform.chmod(0o755)
    output = tmp_path / "output"
    run = subprocess.run(
        [ROOT / "scripts/terraform-drift.sh", "AWS foundation"],
        cwd=repo / FOUNDATION,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_EVENT_NAME": event_name,
            "GITHUB_SHA": SHA,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return run.returncode, output.read_text() if output.exists() else ""


def test_no_changes_is_green_and_says_nothing(tmp_path: Path) -> None:
    assert _drift(tmp_path, 0) == (0, "")


def test_a_change_made_in_the_cloud_is_changes_and_names_what_would_change_without_values(
    tmp_path: Path,
) -> None:
    code, output = _drift(tmp_path, 2)
    assert code == 2
    assert output == (
        "kind=changes\n"
        "summary<<EOF_SUMMARY\n"
        "The AWS foundation differs from main"
        " (a change made in the cloud, or a merge not applied yet):\n" + CHANGES
    )
    assert "secret-ish" not in output


def test_a_push_that_touched_the_foundation_awaits_its_apply(tmp_path: Path) -> None:
    code, output = _drift(tmp_path, 2, event_name="push")
    assert code == 2
    assert output == (
        "kind=pending\n"
        "summary<<EOF_SUMMARY\n"
        f"The AWS foundation awaits the apply of {SHA}, which would change:\n" + CHANGES
    )
    assert "secret-ish" not in output


@pytest.mark.parametrize(
    "touched",
    [
        (".github/workflows/terraform-plan.yml", "infra/gcp/foundation/x.tf"),
        (f"{FOUNDATION}-other/x.tf",),
        None,
    ],
    ids=["other paths", "a sibling directory", "a single commit, no parent"],
)
def test_a_push_that_did_not_touch_the_foundation_is_changes(
    tmp_path: Path, touched: tuple[str, ...] | None
) -> None:
    code, output = _drift(tmp_path, 2, event_name="push", touched=touched)
    assert code == 2
    assert output.startswith("kind=changes\nsummary<<EOF_SUMMARY\nThe AWS foundation differs")


@pytest.mark.parametrize("event_name", ["schedule", "workflow_dispatch"])
def test_a_scheduled_or_manual_run_is_changes_even_after_a_commit_that_touched_it(
    tmp_path: Path, event_name: str
) -> None:
    _, output = _drift(tmp_path, 2, event_name=event_name)
    assert output.startswith("kind=changes\n")


def test_drift_in_outputs_alone_says_so(tmp_path: Path) -> None:
    code, output = _drift(tmp_path, 2, plan={"output_changes": {}})
    assert code == 2
    assert "merge not applied yet):\n- outputs only\n" in output


def test_a_failed_plan_is_red_and_says_it_failed(tmp_path: Path) -> None:
    code, output = _drift(tmp_path, 1)
    assert code == 1
    assert output.startswith("kind=failed\nsummary<<EOF_SUMMARY\n")
    assert "The AWS foundation's plan failed (exit 1): see the run." in output


def test_the_plan_runs_weekly_and_both_foundations_go_through_it() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/terraform-plan.yml").read_text())
    assert workflow[True]["schedule"] == [{"cron": "17 14 * * 3"}]
    for job, foundation in [("foundation", "GCP"), ("aws-foundation", "AWS")]:
        steps = workflow["jobs"][job]["steps"]
        plan = next(s for s in steps if s.get("id") == "plan")
        assert f'scripts/terraform-drift.sh" "{foundation} foundation"' in plan["run"]
        assert workflow["jobs"][job]["outputs"] == {
            "summary": "${{ steps.plan.outputs.summary }}",
            "kind": "${{ steps.plan.outputs.kind }}",
        }


@pytest.mark.parametrize("args", [[], ["a", "b"]])
def test_anything_else_is_refused(args: list[str]) -> None:
    run = subprocess.run(
        [ROOT / "scripts/terraform-drift.sh", *args], capture_output=True, check=False
    )
    assert run.returncode == 2
