"""scripts/terraform-drift.sh (PT-173): terraform-plan.yml's check of one foundation. It exits
as `plan -detailed-exitcode` does, and its `summary` output says what drifted, by action and
address and never a value, or that the plan failed. PT-342: its `kind` output says whether a
merge awaits its apply (a push that touched the foundation), the cloud differs from main, or
the plan failed.

`terraform` is a fake on PATH: `plan` exits with the given code, `show -json` prints a plan.
The script runs in a fake foundation directory under a fake $GITHUB_WORKSPACE, with the
event's JSON in $GITHUB_EVENT_PATH.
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


def _push(added: str = "", modified: str = "", removed: str = "") -> dict[str, object]:
    """A push event with one commit per list, each holding the path if given."""
    return {
        "commits": [
            {"added": [added] if added else [], "modified": [], "removed": []},
            {"added": [], "modified": [modified] if modified else [], "removed": []},
            {"added": [], "modified": [], "removed": [removed] if removed else []},
        ]
    }


def _drift(
    tmp_path: Path,
    plan_exit: int,
    plan: object = PLAN,
    event_name: str = "schedule",
    event: object = None,
) -> tuple[int, str]:
    """Runs in $GITHUB_WORKSPACE/infra/aws/foundation."""
    workspace = tmp_path.resolve() / "workspace"
    (workspace / FOUNDATION).mkdir(parents=True)
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    terraform = tmp_path / "terraform"
    terraform.write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$1" == plan ]]; then exit {plan_exit}; fi\n'
        f'if [[ "$1" == show ]]; then cat {tmp_path}/plan.json; fi\n'
    )
    terraform.chmod(0o755)
    output = tmp_path / "output"
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event or {}))
    run = subprocess.run(
        [ROOT / "scripts/terraform-drift.sh", "AWS foundation"],
        cwd=workspace / FOUNDATION,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_WORKSPACE": str(workspace),
            "GITHUB_EVENT_NAME": event_name,
            "GITHUB_EVENT_PATH": str(event_path),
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
    event = _push(added=f"{FOUNDATION}/budget.tf")
    code, output = _drift(tmp_path, 2, event_name="push", event=event)
    assert code == 2
    assert output == (
        "kind=pending\n"
        "summary<<EOF_SUMMARY\n"
        f"The AWS foundation awaits the apply of {SHA}, which would change:\n" + CHANGES
    )
    assert "secret-ish" not in output


@pytest.mark.parametrize("field", ["added", "modified", "removed"])
def test_a_push_that_added_modified_or_removed_a_foundation_file_awaits_its_apply(
    tmp_path: Path, field: str
) -> None:
    event = _push(**{field: f"{FOUNDATION}/sub/x.tf"})
    code, output = _drift(tmp_path, 2, event_name="push", event=event)
    assert code == 2
    assert output.startswith("kind=pending\n")


def test_a_push_that_touched_only_other_paths_is_changes(tmp_path: Path) -> None:
    event = _push(
        added=".github/workflows/terraform-plan.yml", modified="infra/gcp/foundation/x.tf"
    )
    code, output = _drift(tmp_path, 2, event_name="push", event=event)
    assert code == 2
    assert output.startswith("kind=changes\nsummary<<EOF_SUMMARY\nThe AWS foundation differs")


def test_a_path_that_only_starts_like_the_foundation_is_not_the_foundation(
    tmp_path: Path,
) -> None:
    event = _push(added=f"{FOUNDATION}-other/x.tf")
    _, output = _drift(tmp_path, 2, event_name="push", event=event)
    assert output.startswith("kind=changes\n")


def test_a_manual_run_is_changes_whatever_the_event_lists(tmp_path: Path) -> None:
    event = _push(added=f"{FOUNDATION}/budget.tf")
    _, output = _drift(tmp_path, 2, event_name="workflow_dispatch", event=event)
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
