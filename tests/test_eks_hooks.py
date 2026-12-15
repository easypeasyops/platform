"""The EKS run's hooks (PT-157): scripts/cloud/eks.sh, through scripts/cloud-run.sh eks.

Nothing here calls AWS: the steps a run takes before it has a cluster, and that the
provider-neutral steps name nothing of AWS.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _eks(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [ROOT / "scripts/cloud-run.sh", "eks", *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_run_applies_the_eks_root_with_its_state_under_eks_run_id() -> None:
    """The key is infra/aws/eks's own (main.tf's header): eks/<run_id>/terraform.tfstate."""
    env = dict(ln.split("=", 1) for ln in _eks("env").stdout.splitlines())
    assert (ROOT / env["TF_ROOT"] / "main.tf").exists()
    assert "key=eks/<run_id>/terraform.tfstate" in (ROOT / env["TF_ROOT"] / "main.tf").read_text()
    assert _eks("backend", "b-tfstate", "run-1").stdout.splitlines() == [
        "-backend-config=bucket=b-tfstate",
        "-backend-config=key=eks/run-1/terraform.tfstate",
        "-backend-config=region=us-east-2",  # platform.yaml's aws.region (PT-276)
    ]
    assert env["TF_VAR_region"] == "us-east-2"


@pytest.mark.parametrize(
    ("version", "fails"),
    [
        ({"attributes": {"secret_string": None, "secret_string_wo_version": 1}}, False),
        # What the AWS provider keeps for a write-only version (run 48449717835).
        ({"attributes": {"secret_string": "", "secret_string_wo_version": 1}}, False),
        ({"attributes": {"secret_string": "hunter2"}}, True),
    ],
)
def test_a_secret_value_in_the_state_fails_the_run(version: dict[str, object], fails: bool) -> None:
    """PT-141 on EKS: the generated secrets reach Secrets Manager write-only."""
    state = {"resources": [{"type": "aws_secretsmanager_secret_version", "instances": [version]}]}
    run = _eks("no-secret-in-state", stdin=json.dumps(state))
    assert (run.returncode == 1) == fails, run.stderr


def test_nothing_of_aws_is_left_outside_the_eks_hooks() -> None:
    """An `if eks` outside the hooks, the module or the profile is a contract leak (PT-136)."""
    for path in ("scripts/cloud-run.sh", "scripts/lib/e2e-checks.sh", "scripts/cluster.sh"):
        assert not re.search(r"\baws\b|s3://|amazonaws|\beks\b", (ROOT / path).read_text()), path


@pytest.mark.parametrize(
    ("answer", "passes"),
    [
        ("no answer", True),  # hop limit 1: the token's response dies on the way to the pod
        ("no connection", True),
        ("answered: HTTP/1.1 200 OK", False),  # hop limit 2: the pod could act as the node
        ("", False),  # no shell or no pod: not a pass
    ],
)
def test_a_pod_reaching_the_metadata_service_fails_the_run(answer: str, passes: bool) -> None:
    """PT-199: only Pod Identity hands a pod AWS credentials, so IMDS answers no pod."""
    script = f"""
        source scripts/cloud/eks.sh
        kube() {{
          case "$*" in
            *"get pods"*) echo shortly-staging/shortly-db-1 ;;
            *exec*) printf %s {answer!r} ;;
          esac
        }}
        pass() {{ echo "ok: $*"; }}
        die() {{ echo "FAIL: $*"; exit 1; }}
        cloud_workload_checks
    """
    run = subprocess.run(
        ["bash", "-c", script], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert (run.returncode == 0) == passes, run.stdout + run.stderr
    assert "shortly-staging/shortly-db-1" in run.stdout
