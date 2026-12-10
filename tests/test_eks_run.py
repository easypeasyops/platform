"""The EKS run's CI side (PT-158): .github/workflows/eks-e2e.yml calls cloud-run.yml with
the EKS hooks, as gke-e2e.yml does with GKE's. Nothing here calls AWS.

Dormant while the manual EKS install (PT-157) has a cluster in the account: dispatch only,
no schedule and no push paths, so CI never starts a second cluster beside it.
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


def test_the_eks_run_is_dispatch_only_until_the_manual_install_is_done() -> None:
    assert set(_load(WORKFLOWS / "eks-e2e.yml")[True]) == {"workflow_dispatch"}  # type: ignore[index]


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


def test_the_eks_reaper_is_dispatch_only_and_dry_until_the_manual_install_is_done() -> None:
    """The laptop's EKS cluster (PT-157) carries a run-id tag and outlives 3 hours."""
    workflow = _load(WORKFLOWS / "eks-reaper.yml")
    assert set(workflow[True]) == {"workflow_dispatch"}  # type: ignore[index]
    assert workflow[True]["workflow_dispatch"]["inputs"]["dry-run"]["default"] is True  # type: ignore[index]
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
