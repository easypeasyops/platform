"""scripts/terraform-drift.sh (PT-173): terraform-plan.yml's check of one foundation. It exits
as `plan -detailed-exitcode` does, and its `summary` output says what drifted, by action and
address and never a value, or that the plan failed.

`terraform` is a fake on PATH: `plan` exits with the given code, `show -json` prints a plan.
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


def _drift(tmp_path: Path, plan_exit: int, plan: object = PLAN) -> tuple[int, str]:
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
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return run.returncode, output.read_text() if output.exists() else ""


def test_no_changes_is_green_and_says_nothing(tmp_path: Path) -> None:
    assert _drift(tmp_path, 0) == (0, "")


def test_drift_is_red_and_names_what_would_change_without_values(tmp_path: Path) -> None:
    code, output = _drift(tmp_path, 2)
    assert code == 2
    assert output == (
        "summary<<EOF_SUMMARY\n"
        "The AWS foundation drifted from main:\n"
        '- update `aws_budgets_budget.monthly["ops"]`\n'
        "- delete/create `aws_s3_bucket.state`\n"
        "EOF_SUMMARY\n"
    )
    assert "secret-ish" not in output


def test_drift_in_outputs_alone_says_so(tmp_path: Path) -> None:
    code, output = _drift(tmp_path, 2, plan={"output_changes": {}})
    assert code == 2
    assert "drifted from main:\n- outputs only\n" in output


def test_a_failed_plan_is_red_and_says_it_failed(tmp_path: Path) -> None:
    code, output = _drift(tmp_path, 1)
    assert code == 1
    assert "The AWS foundation's plan failed (exit 1): see the run." in output


def test_the_plan_runs_weekly_and_both_foundations_go_through_it() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/terraform-plan.yml").read_text())
    assert workflow[True]["schedule"] == [{"cron": "17 14 * * 3"}]
    for job, foundation in [("foundation", "GCP"), ("aws-foundation", "AWS")]:
        steps = workflow["jobs"][job]["steps"]
        plan = next(s for s in steps if s.get("id") == "plan")
        assert f'scripts/terraform-drift.sh" "{foundation} foundation"' in plan["run"]
        assert workflow["jobs"][job]["outputs"] == {"summary": "${{ steps.plan.outputs.summary }}"}


@pytest.mark.parametrize("args", [[], ["a", "b"]])
def test_anything_else_is_refused(args: list[str]) -> None:
    run = subprocess.run(
        [ROOT / "scripts/terraform-drift.sh", *args], capture_output=True, check=False
    )
    assert run.returncode == 2
