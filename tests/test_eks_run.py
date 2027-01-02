"""The EKS run's CI side (PT-158): .github/workflows/eks-e2e.yml calls cloud-run.yml with
the EKS hooks, as gke-e2e.yml does with GKE's. Nothing here calls AWS.

Weekly beside the GKE run once the manual EKS install (PT-157) was done: before, a scheduled
run or reaper would have collided with its cluster in the same account.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"


def _load(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(path.read_text())
    return loaded


def test_the_eks_run_calls_the_cloud_run_with_the_eks_hooks() -> None:
    workflow = _load(WORKFLOWS / "eks-e2e.yml")
    job = workflow["jobs"]["eks"]
    assert job["uses"] == "./.github/workflows/cloud-run.yml"
    assert job["with"]["provider"] == "eks"
    assert job["with"]["auth-identity"] == "${{ vars.AWS_CI_ROLE_ARN }}"
    assert job["with"]["state-bucket"] == "${{ vars.AWS_ACCOUNT_ID }}-tfstate"
    assert job["if"] == "vars.AWS_CI_ROLE_ARN != ''"
    assert workflow["concurrency"] == {"group": "eks-e2e", "cancel-in-progress": False}


def test_a_dispatch_can_ask_for_staging_replicas_and_such_a_run_reports_nothing() -> None:
    """PT-316, as gke-e2e.yml: the input reaches cloud-run.yml, and a run with an override
    neither opens nor closes the "EKS e2e is red" issue."""
    workflow = _load(WORKFLOWS / "eks-e2e.yml")
    declared = workflow[True]["workflow_dispatch"]["inputs"]["staging_replicas"]  # type: ignore[index]
    assert (declared["type"], declared["default"]) == ("string", "")
    assert workflow["jobs"]["eks"]["with"]["staging-replicas"] == "${{ inputs.staging_replicas }}"
    (report,) = [
        s
        for s in workflow["jobs"]["report"]["steps"]
        if s.get("name") == "Open, update or close the run's issue"
    ]
    assert report["if"] == (
        "inputs.staging_replicas == '' && inputs.upgrade_from == '' && (needs.eks.result"
        " == 'failure' || github.event_name != 'workflow_dispatch' || inputs.apps)"
    )


def test_the_eks_run_starts_beside_the_gke_run_and_on_a_merge_that_changes_it() -> None:
    """Weekly on gke-e2e.yml's cron, so cloud-runs.yml pairs both clouds on one commit, and
    on main for what the EKS run tests, as gke-e2e.yml (PT-139)."""
    on = _load(WORKFLOWS / "eks-e2e.yml")[True]  # type: ignore[index]
    assert on["schedule"] == _load(WORKFLOWS / "gke-e2e.yml")[True]["schedule"]  # type: ignore[index]
    assert on["push"]["branches"] == ["main"]
    assert {
        "infra/aws/**",
        "deploy/profiles/eks/**",
        "scripts/cloud/eks.sh",
        "scripts/canary-drill.sh",
        "scripts/sample-limit-drill.sh",
        "scripts/lib/alert-drill.sh",
        "scripts/node-drill.sh",
    } <= set(on["push"]["paths"])
    assert "workflow_dispatch" in on


def test_both_cloud_run_jobs_set_up_eks_with_credentials_that_outlast_a_run() -> None:
    """A run job lasts up to 2 hours; the action's default hour ran out mid-install."""
    run = _load(WORKFLOWS / "cloud-run.yml")
    for name in ("run", "teardown"):
        steps = [
            s for s in run["jobs"][name]["steps"] if s.get("uses") == "./.github/actions/setup-eks"
        ]
        assert len(steps) == 1, name
        assert steps[0]["if"] == "inputs.provider == 'eks'"
    action = _load(ROOT / ".github/actions/setup-eks/action.yml")
    creds = next(
        s for s in action["runs"]["steps"] if "configure-aws-credentials@" in s.get("uses", "")
    )
    assert creds["with"]["role-duration-seconds"] == 7200


def test_the_eks_reaper_runs_after_each_eks_run_every_3_hours_and_a_dispatch_is_dry() -> None:
    """PT-203: GitHub drops most cron slots, so each EKS run's end starts a reap too; there
    `inputs` is empty, as on a schedule, so it deletes and reports (a dry run doesn't)."""
    workflow = _load(WORKFLOWS / "eks-reaper.yml")
    on = workflow[True]  # type: ignore[index]
    assert on["workflow_run"] == {"workflows": ["EKS e2e"], "types": ["completed"]}
    assert _load(WORKFLOWS / "eks-e2e.yml")["name"] == "EKS e2e"
    assert on["schedule"] == [{"cron": "53 */3 * * *"}]
    (reap,) = [
        s for s in workflow["jobs"]["reap"]["steps"] if s.get("name") == "Reap what runs left"
    ]
    assert reap["env"]["DRY_RUN"] == "${{ inputs.dry-run }}"
    assert "REAP_AFTER_HOURS" not in reap["env"]
    assert workflow["jobs"]["report"]["if"].startswith("always() && !inputs.dry-run && ")
    assert on["workflow_dispatch"]["inputs"]["dry-run"]["default"] is True
    assert workflow["jobs"]["reap"]["if"] == "vars.AWS_CI_ROLE_ARN != ''"


def test_a_failed_run_shows_why_the_prometheus_operator_made_no_statefulset() -> None:
    """An EKS run's Prometheus stayed Progressing (statefulset not found) and nothing in the
    diagnostics said why: the operator's log and its resources' conditions do."""
    steps = _load(WORKFLOWS / "cloud-run.yml")["jobs"]["run"]["steps"]
    (state,) = [s for s in steps if s.get("name") == "Argo CD state (on failure)"]
    script = state["run"]
    assert "kubectl get prometheus,alertmanager -A -o json" in script
    assert "kubectl -n monitoring logs deploy/kps-operator --tail=40 || true" in script
    program = script.split("kubectl get prometheus,alertmanager -A -o json | jq -r '")[1]
    program = program.split("' || true")[0]
    prometheus = {
        "kind": "Prometheus",
        "metadata": {"namespace": "monitoring", "name": "kps-prometheus"},
        "status": {
            "conditions": [
                {
                    "type": "Reconciled",
                    "status": "False",
                    "reason": "ReconciliationFailed",
                    "message": "no class",
                }
            ]
        },
    }
    out = subprocess.run(
        ["jq", "-r", program],
        input=json.dumps({"items": [prometheus]}),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.splitlines() == [
        "== Prometheus monitoring/kps-prometheus",
        "  condition Reconciled=False ReconciliationFailed: no class",
    ]
