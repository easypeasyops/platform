"""scripts/foundation-apply.sh and foundation-apply.yml (PT-381): an AWS foundation change is
applied only after the owner's approval, only if it is still the plan they approved, and only
where the apply's role may change it.

`terraform` and `gh` are fakes on PATH: `plan` exits with the given code, `show -json` prints a
plan, `apply` leaves a file, and `gh api` answers with the environment's rules. The script runs
in the foundation of a small git clone, whose origin's main can move on.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FOUNDATION = "infra/aws/foundation"
EMAIL = "owner@example.com"
REVIEWED = {
    "protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]}],
    "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True},
}
GIT = ["git", "-c", "commit.gpgsign=false", "-c", "user.name=t", "-c", "user.email=t@example.com"]


def _change(address: str, after: object = None, actions: tuple[str, ...] = ("update",)) -> Any:
    return {
        "address": address,
        "type": address.split(".")[0],
        "change": {"actions": list(actions), "before": {}, "after": after or {}},
    }


BUDGET = _change("aws_budgets_budget.monthly", {"limit_amount": "20", "email": EMAIL})
ROLE = _change('aws_iam_role_policy.pods["backups"]', {"policy": "{}"})


def _git(cwd: Path, *args: str) -> None:
    subprocess.run([*GIT, "-C", str(cwd), *args], check=True, capture_output=True)


def _commit(repo: Path, path: str, text: str) -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", path)


class Run:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.origin = tmp_path / "origin"
        self.origin.mkdir()
        _git(self.origin, "init", "-q", "-b", "main")
        _commit(self.origin, f"{FOUNDATION}/main.tf", "first")
        self.clone = tmp_path / "clone"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)
        self.applied = tmp_path / "applied"

    def __call__(
        self,
        *args: str,
        changes: tuple[Any, ...] = (BUDGET,),
        plan_exit: int = 2,
        rules: object = REVIEWED,
        branches: str = "main",
        email: str = EMAIL,
    ) -> tuple[int, dict[str, str], str]:
        (self.tmp / "plan.json").write_text(json.dumps({"resource_changes": changes}))
        (self.tmp / "rules.json").write_text(json.dumps(rules))
        names = {"branch_policies": [{"name": n} for n in branches.split(",")]}
        (self.tmp / "branches.json").write_text(json.dumps(names))
        fakes = {
            "terraform": (
                f'case "$1" in plan) exit {plan_exit} ;; show) cat {self.tmp}/plan.json ;; '
                f'apply) echo "$@" >{self.applied} ;; esac\n'
            ),
            "gh": (
                'case "$2" in */deployment-branch-policies) '
                f'jq -r "$4" {self.tmp}/branches.json ;; '
                f"*) {'exit 1' if rules is None else f'cat {self.tmp}/rules.json'} ;; esac\n"
            ),
        }
        for name, body in fakes.items():
            (self.tmp / name).write_text(f"#!/usr/bin/env bash\n{body}")
            (self.tmp / name).chmod(0o755)
        output = self.tmp / "output"
        output.unlink(missing_ok=True)
        run = subprocess.run(
            [ROOT / "scripts/foundation-apply.sh", *args],
            cwd=self.clone / FOUNDATION,
            env={
                **os.environ,
                "PATH": f"{self.tmp}:{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
                "GITHUB_REPOSITORY": "example/platform",
                "TF_VAR_budget_email": email,
            },
            capture_output=True,
            text=True,
            check=False,
        )
        text = output.read_text() if output.exists() else ""
        values = dict(ln.split("=", 1) for ln in text.splitlines() if ln.startswith(("k", "d")))
        return run.returncode, values, run.stdout + run.stderr


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_the_plan_waits_for_approval_and_shows_no_value(run: Run) -> None:
    code, out, text = run("plan", changes=(BUDGET, ROLE))
    assert (code, out["kind"]) == (0, "apply")
    assert "- update `aws_budgets_budget.monthly`\n- update `aws_iam_role_policy.pods" in text
    assert EMAIL not in text
    assert not run.applied.exists()


def test_the_approved_plan_is_applied(run: Run) -> None:
    _, out, _ = run("plan")
    code, _, text = run("apply", out["digest"])
    assert code == 0, text
    assert run.applied.read_text().strip() == "apply -input=false -lock-timeout=60s tfplan"


def test_a_plan_that_differs_from_the_approved_one_is_not_applied(run: Run) -> None:
    """The same address with another value, so a list of addresses alone wouldn't show it."""
    _, out, _ = run("plan")
    other = _change("aws_budgets_budget.monthly", {"limit_amount": "2000", "email": EMAIL})
    code, _, text = run("apply", out["digest"], changes=(other,))
    assert code == 1
    assert "not the one approved" in text
    assert not run.applied.exists()


def test_the_digest_doesnt_depend_on_the_budgets_address(run: Run) -> None:
    """The digest is public: with the address in it, a guess at the address could be checked."""
    _, first, _ = run("plan")
    other = "b@example.com"
    changed = _change("aws_budgets_budget.monthly", {"limit_amount": "20", "email": other})
    _, second, _ = run("plan", changes=(changed,), email=other)
    assert first["digest"] == second["digest"]


@pytest.mark.parametrize(
    "address",
    [
        "aws_iam_role.ci_apply",
        "aws_iam_role_policy.ci_apply",
        "aws_iam_role_policy_attachment.ci_apply_read",
        "aws_iam_policy.boundary",
        "aws_iam_openid_connect_provider.github",
        "aws_s3_bucket.state",
        "aws_s3_account_public_access_block.this",
        "aws_something_new.x",
    ],
)
def test_a_plan_with_something_only_the_laptop_may_change_is_left_to_it(
    run: Run, address: str
) -> None:
    code, out, text = run("plan", changes=(BUDGET, _change(address)))
    assert (code, out["kind"]) == (0, "laptop")
    assert f"- `{address}`" in text
    code, _, _ = run("apply", out["digest"], changes=(BUDGET, _change(address)))
    assert code == 1
    assert not run.applied.exists()


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        ({"rules": None}, "doesn't exist"),
        ({"rules": {"protection_rules": [{"type": "branch_policy"}]}}, "nobody's approval"),
        ({"branches": "main,feature/*"}, "more than main"),
        ({"rules": {**REVIEWED, "deployment_branch_policy": None}}, "more than main"),
    ],
    ids=["no environment", "no reviewer", "another branch", "any branch"],
)
def test_an_environment_that_doesnt_wait_for_the_owner_applies_nothing(
    run: Run, setup: dict[str, Any], why: str
) -> None:
    _, out, _ = run("plan")
    for args in (("plan",), ("apply", out["digest"])):
        code, _, text = run(*args, **setup)
        assert code == 1
        assert why in text
    assert not run.applied.exists()


def test_a_run_main_has_moved_past_applies_nothing(run: Run) -> None:
    _, out, _ = run("plan")
    _commit(run.origin, "docs/x.md", "elsewhere")
    assert run("apply", out["digest"])[0] == 0
    run.applied.unlink()
    _commit(run.origin, f"{FOUNDATION}/main.tf", "newer")
    code, _, text = run("apply", out["digest"])
    assert code == 1
    assert "newer AWS foundation" in text
    assert not run.applied.exists()


@pytest.mark.parametrize(
    "extra", [{"previous_address": "aws_s3_bucket.old"}, {"importing": {"id": "x"}}]
)
def test_a_move_or_an_import_is_a_change_too(run: Run, extra: dict[str, Any]) -> None:
    """Terraform calls it a no-op, and it still changes the state."""
    change = _change("aws_s3_bucket.state", actions=("no-op",))
    if "importing" in extra:
        change["change"] |= extra
    else:
        change |= extra
    _, out, text = run("plan", changes=(BUDGET, change))
    assert out["kind"] == "laptop"
    assert "- `aws_s3_bucket.state`" in text


def test_no_changes_needs_no_approval_and_a_failed_plan_is_red(run: Run) -> None:
    assert run("plan", changes=(), plan_exit=0)[1]["kind"] == "none"
    assert run("plan", plan_exit=1)[0] == 1


def test_only_the_approved_job_gets_the_apply_role() -> None:
    text = (ROOT / ".github/workflows/foundation-apply.yml").read_text()
    jobs = yaml.safe_load(text)["jobs"]
    holders = [n for n, j in jobs.items() if "AWS_CI_APPLY_ROLE_ARN" in json.dumps(j["steps"])]
    assert holders == ["apply"]
    assert jobs["apply"]["environment"] == "foundation-apply"
    assert jobs["apply"]["if"] == "needs.plan.outputs.kind == 'apply'"
    assert "environment" not in jobs["plan"]
    dormant = "vars.AWS_CI_APPLY_ROLE_ARN != '' && github.ref == 'refs/heads/main'"
    assert jobs["plan"]["if"] == dormant
