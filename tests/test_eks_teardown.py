"""The EKS run's teardown hooks (PT-158): scripts/cloud/eks.sh's drain wait and leftovers,
through scripts/cloud-run.sh eks, with a fake aws CLI. Nothing here calls AWS.
"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LB = "arn:aws:elasticloadbalancing:us-east-2:1:loadbalancer/net/k8s-front/1"
TG = "arn:aws:elasticloadbalancing:us-east-2:1:targetgroup/k8s-front/2"


def _eks(
    tmp_path: Path, *args: str, answers: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """scripts/cloud-run.sh eks with a fake aws: `answers` maps a pattern of its arguments
    (a bash case pattern, the first that matches wins) to what it prints; anything else
    prints nothing. Returns the run and every aws call."""
    calls = tmp_path / "aws-calls"
    cases = "".join(f"  {k}) printf '%b\\n' '{v}' ;;\n" for k, v in (answers or {}).items())
    aws = tmp_path / "aws"
    aws.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        "  'sts get-caller-identity'*) echo 111122223333 ;;\n"
        "  's3api head-bucket'*) exit 1 ;;\n"
        f"{cases}  *) ;;\nesac\n"
    )
    aws.chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/cloud-run.sh", "eks", *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STATE_BUCKET": "s-tfstate"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run, calls.read_text().splitlines() if calls.exists() else []


THE_RUNS_NLB = {
    "'elbv2 describe-load-balancers'*": LB,
    "'elbv2 describe-target-groups'*": TG,
    "*'describe-tags --resource-arns arn:aws:elasticloadbalancing:us-east-2:1:loadbalancer'*": LB,
}


def test_nothing_left_passes(tmp_path: Path) -> None:
    run, _ = _eks(tmp_path, "leftovers", "gh-1-1", "2026-12-14T13:41:00Z")
    assert run.returncode == 0, run.stderr
    assert "run gh-1-1 left nothing: no cluster, instance, NAT gateway" in run.stdout


def test_what_the_controllers_and_terraform_left_is_named(tmp_path: Path) -> None:
    answers = {
        **THE_RUNS_NLB,
        "'ec2 describe-security-groups --filters Name=tag:elbv2.k8s.aws/cluster,'*": "sg-lbc",
        "'ec2 describe-volumes --filters Name=tag:run-id,Values=gh-1-1 Name=tag-key,'*": "vol-pvc",
        "'ec2 describe-vpcs'*": "vpc-1",
        "'eks list-clusters'*": "platform-gh-1-1",
    }
    run, _ = _eks(tmp_path, "leftovers", "gh-1-1", "2026-12-14T13:41:00Z", answers=answers)
    assert run.returncode == 1
    for line in (
        "cluster platform-gh-1-1",
        "vpcs vpc-1",
        f"load-balancer {LB}",
        "security-group sg-lbc",
        "volume vol-pvc",
    ):
        assert line in run.stdout.splitlines(), line
    assert f"target-group {TG}" not in run.stdout  # tagged for another cluster
    assert "run gh-1-1 left 5 resources in AWS" in run.stderr


def test_a_refused_list_fails_the_leftovers_rather_than_reading_as_nothing_left(
    tmp_path: Path,
) -> None:
    run, _ = _eks(
        tmp_path,
        "leftovers",
        "gh-1-1",
        "x",
        answers={"'ec2 describe-vpcs'*": "denied >&2; exit 254"},
    )
    assert run.returncode != 0
    assert "left nothing" not in run.stdout


def test_the_drain_also_waits_on_what_the_controllers_made_in_aws(tmp_path: Path) -> None:
    """Nothing in the cluster and nothing in AWS: drained, naming what it waited on."""
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n  *"get svc -A -o json"*) echo \'{"items": []}\' ;;\nesac\n'
    )
    kubectl.chmod(0o755)
    run, calls = _eks(tmp_path, "drain", "gh-1-1")
    assert run.returncode == 0, run.stderr
    assert "no load balancer, target group, Load Balancer Controller security group" in run.stdout
    assert any(
        "describe-security-groups --filters Name=tag:elbv2.k8s.aws/cluster," in c for c in calls
    )
