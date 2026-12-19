"""The EKS run's teardown hooks (PT-158): scripts/cloud/eks.sh's drain wait, leftovers and
reaper, through scripts/cloud-run.sh eks, with a fake aws CLI. Nothing here calls AWS.
"""

import os
import subprocess
from pathlib import Path

import jmespath

ROOT = Path(__file__).resolve().parent.parent
OLD = "2026-01-01T00:00:00+00:00"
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
        f"{cases}  'eks describe-cluster'*) exit 254 ;;\n"  # as AWS, for a cluster not named above
        "  *) ;;\nesac\n"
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
    run, calls = _eks(tmp_path, "leftovers", "gh-1-1", "2026-12-14T13:41:00Z")
    assert run.returncode == 0, run.stderr
    assert "run gh-1-1 left nothing: no cluster, instance, NAT gateway" in run.stdout
    # The CLI refuses --filters there (run 48449717835); every other EC2 describe takes it.
    nat = [c for c in calls if c.startswith("ec2 describe-nat-gateways")]
    assert nat
    assert all(" --filter Name=" in c for c in nat)
    ec2 = [c for c in calls if c.startswith("ec2 describe-") and c not in nat]
    assert ec2
    assert all(" --filters " in c for c in ec2)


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


OLD_RUN = {
    "'eks list-clusters --query clusters'*": "platform-gh-1-1\\tplatform-gh-2-1",
    "'eks describe-cluster --name platform-gh-1-1 --query'*": OLD,
    "'eks describe-cluster --name platform-gh-2-1 --query'*": "2999-01-01T00:00:00+00:00",
    "'eks list-nodegroups --cluster-name platform-gh-1-1'*": "main",
    "'ec2 describe-vpcs --filters Name=tag:run-id,Values=gh-1-1'*": "vpc-1",
    "'ec2 describe-subnets --filters Name=vpc-id,Values=vpc-1'*": "subnet-a\\tsubnet-b",
    "*'--prefix eks/gh-1-1/'*": "eks/gh-1-1/terraform.tfstate",
}


def test_the_reaper_deletes_an_old_run_in_order_and_goes_red(tmp_path: Path) -> None:
    run, calls = _eks(tmp_path, "reap", answers=OLD_RUN)
    assert run.returncode == 1
    assert "reaped 5 resources a run left" in run.stderr  # the state is dropped, not counted
    deletes = [c for c in calls if " delete-" in c or c.startswith("s3 rm")]
    assert deletes == [
        "eks delete-nodegroup --cluster-name platform-gh-1-1 --nodegroup-name main",
        "eks delete-cluster --name platform-gh-1-1",
        "ec2 delete-subnet --subnet-id subnet-a",
        "ec2 delete-subnet --subnet-id subnet-b",
        "ec2 delete-vpc --vpc-id vpc-1",
        "s3 rm s3://s-tfstate/eks/gh-1-1/terraform.tfstate",
    ]
    assert "eks wait cluster-deleted --name platform-gh-1-1" in calls
    assert not [c for c in calls if "platform-gh-2-1" in c and "delete" in c]  # a live run


def test_the_reaper_query_picks_every_route_table_but_the_main_one(tmp_path: Path) -> None:
    """PT-319: the fake aws ignores --query, so run the one the reaper sent on a response
    shaped like the live one. JMESPath's `!` binds tighter than a filter: `!Associations[?Main]`
    is `(!Associations)[?Main]`, null for every table, so no route table was ever deleted
    and DeleteVpc failed with DependencyViolation."""
    _, calls = _eks(tmp_path, "reap", answers=OLD_RUN)
    # Listed twice: before the run's first deletion (PT-328), and where it deletes them.
    queries = {
        c.split(" --query ")[1].split(" --output ")[0]
        for c in calls
        if c.startswith("ec2 describe-route-tables --filters Name=vpc-id,Values=vpc-1 ")
    }
    (query,) = queries
    response = {
        "RouteTables": [
            {"RouteTableId": "rtb-main", "Associations": [{"Main": True, "SubnetId": None}]},
            {"RouteTableId": "rtb-orphan", "Associations": []},
            {
                "RouteTableId": "rtb-subnet",
                "Associations": [{"Main": False, "SubnetId": "subnet-a"}],
            },
        ]
    }
    assert jmespath.search(query, response) == ["rtb-orphan", "rtb-subnet"]


# A listing the fake aws fails, as AWS does on throttling or an expired token: the answer
# closes _eks's quoted printf, so it prints to stderr and exits 254.
FAILS = "throttled' >&2; exit 254; '"


def test_a_failed_listing_stops_the_reap_before_it_deletes_anything(tmp_path: Path) -> None:
    """PT-328: a listing in a `for` list read a failure as no resources, so the reap went
    on and dropped the run's state with its volumes still up."""
    answers = {"'ec2 describe-volumes --filters Name=tag:run-id,Values=gh-1-1'*": FAILS, **OLD_RUN}
    run, calls = _eks(tmp_path, "reap", answers=answers)
    assert run.returncode != 0
    assert "listing volumes failed" in run.stderr
    assert not [c for c in calls if " delete-" in c or c.startswith("s3 rm")]


def test_a_failed_listing_in_old_runs_fails_rather_than_finding_no_runs(tmp_path: Path) -> None:
    run, calls = _eks(tmp_path, "reap", answers={"'eks list-clusters --query clusters'*": FAILS})
    assert run.returncode != 0
    assert "nothing older than" not in run.stdout
    assert "listing clusters failed" in run.stderr
    # One of a run's ages, with the cluster that ages it listed: still nothing deleted.
    run, calls = _eks(
        tmp_path,
        "reap",
        answers={
            "'secretsmanager list-secrets --filters Key=tag-key,Values=run-id --query'*": FAILS,
            **OLD_RUN,
        },
    )
    assert run.returncode != 0
    assert "listing secrets failed" in run.stderr
    assert not [c for c in calls if " delete-" in c or c.startswith("s3 rm")]


def test_what_the_cluster_takes_with_it_is_listed_again_after_it_goes(tmp_path: Path) -> None:
    """A node's disk goes with its node, EKS's security group with the cluster: deleting
    from the list taken before them would fail on NotFound (PT-328's review)."""
    _, calls = _eks(tmp_path, "reap", answers=OLD_RUN)
    gone = calls.index("eks wait cluster-deleted --name platform-gh-1-1")
    for listing in (
        "ec2 describe-volumes --filters Name=tag:run-id,Values=gh-1-1 ",
        "ec2 describe-instances --filters Name=tag:run-id,Values=gh-1-1 ",
        "ec2 describe-security-groups --filters Name=vpc-id,Values=vpc-1 ",
    ):
        at = [i for i, c in enumerate(calls) if c.startswith(listing)]
        assert at[0] < calls.index(
            "eks delete-nodegroup --cluster-name platform-gh-1-1 --nodegroup-name main"
        ), listing
        assert at[-1] > gone, listing


def test_a_dry_run_deletes_nothing(tmp_path: Path) -> None:
    run, calls = _eks(tmp_path, "reap", "--dry-run", answers=OLD_RUN)
    assert run.returncode == 0, run.stderr
    assert "reap cluster platform-gh-1-1" in run.stdout
    assert "dry run: would reap 5" in run.stdout
    assert "drop state s3://s-tfstate/eks/gh-1-1/terraform.tfstate" in run.stdout
    assert not [c for c in calls if " delete-" in c or " wait " in c or c.startswith("s3 rm")]


def test_a_run_found_only_by_its_state_is_reaped(tmp_path: Path) -> None:
    """A VPC has no creation time: a run left with only one is aged by its state."""
    answers = {
        "*'--prefix eks/ --query Contents[].[Key,LastModified]'*": (
            f"eks/gh-3-1/terraform.tfstate\\t{OLD}"
        ),
        "'ec2 describe-vpcs --filters Name=tag:run-id,Values=gh-3-1'*": "vpc-3",
    }
    run, calls = _eks(tmp_path, "reap", answers=answers)
    assert run.returncode == 1
    assert "ec2 delete-vpc --vpc-id vpc-3" in calls


def test_a_run_that_left_only_its_state_is_green(tmp_path: Path) -> None:
    """Every run leaves its state, a clean teardown too (PT-202): it is deleted, not red."""
    answers = {
        "*'--prefix eks/ --query Contents[].[Key,LastModified]'*": (
            f"eks/gh-4-1/terraform.tfstate\\t{OLD}"
        ),
        "*'--prefix eks/gh-4-1/'*": "eks/gh-4-1/terraform.tfstate",
    }
    run, calls = _eks(tmp_path, "reap", answers=answers)
    assert run.returncode == 0, run.stderr
    assert "nothing older than" in run.stdout
    assert "s3 rm s3://s-tfstate/eks/gh-4-1/terraform.tfstate" in calls


def test_nothing_old_is_green(tmp_path: Path) -> None:
    run, _ = _eks(tmp_path, "reap")
    assert run.returncode == 0, run.stderr
    assert "nothing older than" in run.stdout
