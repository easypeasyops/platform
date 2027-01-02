"""The weekly GKE run (PT-120): .github/workflows/gke-e2e.yml, and scripts/cloud-run.sh with
the GKE hooks (scripts/cloud/gke.sh, PT-152).

Nothing here calls GCP. The workflow is dormant until the foundation's repository
variables exist; once awake, a failed or cancelled run still tears down, in order (what
Kubernetes made in GCP, then Terraform's own, then a check that nothing is left). A
workflow that acts as CI in GCP must be one the foundation's provider admits.
"""

import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"


def _workflow(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text())
    return loaded


def _acts_in_gcp(job: dict[str, Any]) -> bool:
    """A job that authenticates to GCP itself, or through cloud-run.yml's GKE setup."""
    if job.get("uses") == "./.github/workflows/cloud-run.yml":
        return bool(job["with"]["provider"] == "gke")
    return any("google-github-actions/auth@" in s.get("uses", "") for s in job.get("steps", []))


def _gcp_workflows() -> set[str]:
    """The provider admits a token by its workflow_ref, the calling workflow's file."""
    return {
        p.name
        for p in WORKFLOWS.glob("*.yml")
        if "workflow_call" not in _workflow(p.name)[True]  # type: ignore[index]
        and any(_acts_in_gcp(j) for j in _workflow(p.name)["jobs"].values())
    }


def _run_steps(job: str = "run") -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _workflow("cloud-run.yml")["jobs"][job]["steps"]
    return steps


def test_every_workflow_acting_in_gcp_is_admitted_by_the_foundation() -> None:
    """The provider admits a token only from the workflows in ci_workflows (wif.tf): one
    missing there fails auth with "rejected by the attribute condition"."""
    variables = (ROOT / "infra/gcp/foundation/variables.tf").read_text()
    block = variables[variables.index('variable "ci_workflows"') :]
    default = re.search(r"default\s*=\s*\[([^\]]*)\]", block)
    assert default
    assert set(re.findall(r'"([^"]+)"', default[1])) == _gcp_workflows()


@pytest.mark.parametrize("name", sorted(_gcp_workflows()))
def test_gcp_workflows_sleep_until_the_foundation_is_bootstrapped(name: str) -> None:
    """A job that authenticates to GCP is gated; its report job (scripts/run-issue.sh) runs
    only after it ran, so a skipped one reports nothing. One that assumes the AWS CI role
    sleeps until the AWS foundation is bootstrapped. Anything after the gate only narrows it
    (terraform-plan.yml's pull-request plan, PT-342). A cloud run's ztest jobs (PT-341) act
    in no cloud: `onboard` sleeps behind the same vars gate, `remove` runs only after it."""
    for job_id, job in _workflow(name)["jobs"].items():
        if job.get("environment") == "ztest" and job_id == "remove":
            assert job["if"] == "always() && needs.onboard.result != 'skipped'"
            assert "onboard" in job["needs"]
        elif job.get("environment") == "ztest" and job_id == "onboard":
            assert job["if"].startswith(
                "vars.GCP_WORKLOAD_IDENTITY_PROVIDER != '' && vars.ZTEST_ONBOARDING == 'on' && "
            )
        elif _acts_in_gcp(job):
            assert re.fullmatch(
                r"vars\.GCP_WORKLOAD_IDENTITY_PROVIDER != ''( && \(.*\))?", job["if"]
            )
        elif any("configure-aws-credentials@" in s.get("uses", "") for s in job.get("steps", [])):
            assert re.fullmatch(r"vars\.AWS_CI_ROLE_ARN != ''( && \(.*\))?", job["if"])
        else:
            assert "result == 'failure' || needs." in job["if"]


def test_the_run_tears_down_in_order_whatever_happened() -> None:
    """In a job of its own, after the run job whatever it did: the verdict doesn't wait for
    the teardown, and nothing of the teardown is left in the run job."""
    teardown_job = _workflow("cloud-run.yml")["jobs"]["teardown"]
    assert (teardown_job["needs"], teardown_job["if"]) == ("run", "always()")
    assert not [s for s in _run_steps() if re.search(r"destroy|drain|leftovers", s.get("run", ""))]
    steps = _run_steps("teardown")
    names = [s.get("name", s.get("uses", "")) for s in steps]
    teardown = [
        "Drain what Kubernetes made in the cloud",
        "Destroy the cluster",
        "Nothing left in the cloud",
    ]
    at = [names.index(n) for n in teardown]
    assert at == sorted(at)
    for i in at:
        assert steps[i]["if"].startswith("always() && ")
    assert 'scripts/cloud-run.sh "$PROVIDER" drain "$RUN_ID"' in steps[at[0]]["run"]
    assert 'terraform -chdir="$TF_ROOT" destroy' in steps[at[1]]["run"]
    assert 'scripts/cloud-run.sh "$PROVIDER" leftovers' in steps[at[2]]["run"]


def test_the_destroy_leaves_the_node_pool_to_the_clusters_deletion() -> None:
    """Terraform deletes the pool, then the cluster: 3 to 4 minutes for what deleting the
    cluster does. The hooks name it (CLOUD_TF_FORGET) and it leaves the state first."""
    forget = subprocess.run(
        [ROOT / "scripts/cloud-run.sh", "gke", "forget"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert forget == ["module.gke.google_container_node_pool.spot"]
    module, kind, name = forget[0].split(".")[1:]
    assert f'module "{module}"' in (ROOT / "infra/gcp/gke/main.tf").read_text()
    assert f'resource "{kind}" "{name}"' in (ROOT / "infra/gcp/modules/gke/cluster.tf").read_text()
    destroy = next(s for s in _run_steps("teardown") if s.get("name") == "Destroy the cluster")[
        "run"
    ]
    assert (
        destroy.index('"$PROVIDER" forget') < destroy.index("state rm") < destroy.index(" destroy ")
    )


def test_the_teardown_doesnt_wait_on_a_lock_its_cancelled_run_left() -> None:
    """A run cancelled during its apply leaves the state locked; the teardown, which runs
    only after the run job ended, writes the state without the lock (run 48003114109)."""
    destroy = next(s for s in _run_steps("teardown") if s.get("name") == "Destroy the cluster")[
        "run"
    ]
    commands = [line for line in destroy.splitlines() if "terraform " in line]
    assert commands
    assert all("-lock=false" in c for c in commands), commands


INSTALL = "Install the platform (profile ${{ inputs.provider }})"
APPS_CHECK = "The apps, as kind's e2e checks them"
# PT-316: each drill runs whatever the drills before it did (cancelled() only stops them all),
# as long as there is a cluster with the platform on it (and, with apps, the apps' checks passed).
_CLUSTER_UP = "steps.create.outcome == 'success' && steps.install.outcome == 'success'"
ANY_RUN_IF = f"!cancelled() && {_CLUSTER_UP} && (!inputs.apps || steps.apps.outcome == 'success')"
WITH_APPS_IF = f"!cancelled() && inputs.apps && {_CLUSTER_UP} && steps.apps.outcome == 'success'"


def test_the_checks_start_right_after_the_install() -> None:
    """PT-146: no wait for GKE's control-plane resize in between (up to 8 minutes in run
    46972964586); the checks' kubectl calls try again through its refusals. PT-338: only the
    upgrade (its setup-uv and its step) runs between them, and it takes no such wait."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    between = steps[names.index(INSTALL) + 1 : names.index(APPS_CHECK)]
    assert [(s.get("uses", "").split("@")[0], s.get("id")) for s in between] == [
        ("astral-sh/setup-uv", None),
        ("", "upgrade"),
    ]
    assert not [s for s in between if "control-plane" in s.get("run", "")]


def _kube(tmp_path: Path, errors: list[str]) -> subprocess.CompletedProcess[str]:
    """scripts/lib/e2e-checks.sh's kube, with a fake kubectl that fails with each of
    `errors` in turn, then prints "ok", and a sleep that doesn't wait."""
    for i, e in enumerate(errors):
        (tmp_path / f"error{i}").write_text(e)
    (tmp_path / "kubectl").write_text(
        "#!/usr/bin/env bash\n"
        f"n=$(cat {tmp_path}/calls 2>/dev/null || echo 0); echo $((n + 1)) >{tmp_path}/calls\n"
        f"if [[ -f {tmp_path}/error$n ]]; then cat {tmp_path}/error$n >&2; exit 1; fi\n"
        "echo ok\n"
    )
    (tmp_path / "sleep").write_text("#!/usr/bin/env bash\n")
    for f in ("kubectl", "sleep"):
        (tmp_path / f).chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source {ROOT}/scripts/lib/e2e-checks.sh; kube get ns"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_kube_tries_again_while_the_api_server_refuses(tmp_path: Path) -> None:
    refused = "The connection to the server 34.1.2.3 was refused - did you specify the right host?"
    dial = "Get https://34.1.2.3/api: dial tcp: connect: connection refused"
    run = _kube(tmp_path, [refused, dial])
    assert run.returncode == 0, run.stderr
    assert run.stdout == "ok\n"
    assert run.stderr.count("can't be reached") == 2


def test_kube_fails_at_once_on_any_other_error(tmp_path: Path) -> None:
    run = _kube(tmp_path, ['Error from server (NotFound): namespaces "x" not found'])
    assert run.returncode == 1
    assert "NotFound" in run.stderr
    assert "can't be reached" not in run.stderr
    assert (tmp_path / "calls").read_text().strip() == "1"


def _deploy(replicas: int) -> str:
    return f'{{"kind": "Deployment", "spec": {{"replicas": {replicas}}}}}'


@pytest.mark.parametrize(
    ("answer", "replicas"),
    [
        (_deploy(1), "1"),  # one name: kubectl answers with the object, not a List
        (f'{{"kind": "List", "items": [{_deploy(2)}, {_deploy(1)}]}}', "3"),
        ('{"kind": "StatefulSet", "spec": {}}', "1"),  # unset: Kubernetes runs 1
        (_deploy(0), "0"),  # dbcanary-ops: its ServiceMonitor is skipped
    ],
)
def test_workload_replicas_reads_one_object_and_a_list(
    tmp_path: Path, answer: str, replicas: str
) -> None:
    """PT-159: a namespace with one workload counted 0 replicas, so its ServiceMonitor
    targets were skipped as scaled to zero, never checked."""
    (tmp_path / "answer.json").write_text(answer)
    (tmp_path / "kubectl").write_text(f"#!/usr/bin/env bash\ncat {tmp_path}/answer.json\n")
    (tmp_path / "kubectl").chmod(0o755)
    run = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; source {ROOT}/scripts/lib/e2e-checks.sh;"
            " workload_replicas ns deployment.apps/app",
        ],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == replicas


def _gke_run(
    tmp_path: Path, *args: str, listed: dict[str, str] | None = None, refused: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """scripts/cloud-run.sh gke with a fake gcloud: `listed` maps the start of a list command
    ("compute disks list") to what it prints, the others print nothing; `refused` is one
    that fails. Returns the run and the delete commands gcloud was given."""
    calls = tmp_path / "deletes"
    cases = "".join(f'  "{k}"*) echo "{v}" ;;\n' for k, v in (listed or {}).items())
    if refused:
        cases = f'  "{refused}"*) echo refused >&2; exit 1 ;;\n' + cases
    gcloud = tmp_path / "gcloud"
    deletes = f'  *" delete "*|"storage rm "*) echo "$*" >>{calls} ;;\n'
    gcloud.write_text(f'#!/usr/bin/env bash\ncase "$*" in\n{deletes}{cases}  *) ;;\nesac\n')
    gcloud.chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/cloud-run.sh", "gke", *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STATE_BUCKET": "p-tfstate"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run, calls.read_text().splitlines() if calls.exists() else []


def _fake_kubectl(tmp_path: Path, namespaces: str, sources: str) -> None:
    """A kubectl for `check`: the Gateway's address, every app off, `get ns -l` answered by
    the labels in `namespaces`, the front door Service's source ranges, and no trace
    collector (traces_check skips)."""
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        "ns() { for k in ${sel//,/ }; do"
        ' [[ " $2 " == *" $k "* ]] || return 0; done; echo "namespace/$1"; }\n'
        'case "$*" in\n'
        '  *"get gateway"*) echo 203.0.113.1 ;;\n'
        f"  *\"get service front-door\"*) echo '{sources}' ;;\n"
        '  *"get application"*) echo true ;;\n'
        '  *"get deployment trace-collector"*) exit 1 ;;\n'
        '  "get ns -l "*) sel=$4\n'
        f"{namespaces}"
        "  ;;\n"
        "esac\n"
    )
    kubectl.chmod(0o755)


def test_check_takes_the_apps_namespaces_not_the_provenance_canarys(tmp_path: Path) -> None:
    """GKE run 46810744072: the canary's namespace carries the app label (the policies treat
    it as shortly's) but holds no workload, and `check` failed on it. The ApplicationSet
    sets the app and the env label; the canary's Application only the app's. A fake kubectl
    answers `get ns -l` by those labels, and calls every app's environment off, so no
    e2e_checks run."""
    labels = {
        "shortly-staging": "easypeasyops.github.io/app easypeasyops.github.io/env",
        "provenance-canary": "easypeasyops.github.io/app",
    }
    namespaces = "".join(f'  ns {n} "{v}"\n' for n, v in labels.items())
    _fake_kubectl(tmp_path, namespaces, '["198.51.100.4/32"]')
    run, _ = _gke_run(tmp_path, "check")
    assert run.returncode == 0, run.stderr
    assert "front door admits only" in run.stdout
    assert "== shortly-staging: off" in run.stdout
    assert "provenance-canary" not in run.stdout
    assert "skip traces: no collector in traces (TRACES off)" in run.stdout


def test_check_fails_when_the_front_door_admits_every_address(tmp_path: Path) -> None:
    """PT-149: a GKE run's front door admits only its runner. A Service without source
    ranges (install not handed front_door_sources) is open to the internet: fail."""
    _fake_kubectl(
        tmp_path,
        '  ns shortly-staging "easypeasyops.github.io/app easypeasyops.github.io/env"\n',
        "",
    )
    run, _ = _gke_run(tmp_path, "check")
    assert run.returncode == 1
    assert "admits every address" in run.stderr


def test_the_restore_drill_runs_after_the_apps_checks_and_before_the_teardown() -> None:
    """PT-137: the run installs the backups (no SeaweedFS: the bucket is the run's) and
    proves one restores, from the bucket the create step made."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    drill = names.index("The restore drill")
    assert names.index("The apps, as kind's e2e checks them") < drill
    # the teardown is the next job
    assert names[drill + 1 :] == ["The node drill", "Argo CD state (on failure)"]
    assert 'scripts/cloud-run.sh "$PROVIDER" drill' in steps[drill]["run"]
    assert ".bucket.value.url" in steps[drill]["run"]
    (install,) = [s for s in steps if s.get("name") == INSTALL]
    assert install["env"]["BACKUPS"] == "1"


def test_the_canary_drill_runs_with_the_apps_after_their_checks_and_before_the_restore_drill() -> (
    None
):
    """PT-304: the run job's step that runs scripts/canary-drill.sh, only when the run has apps."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    assert names.count("The canary drill") == 1
    canary = names.index("The canary drill")
    assert (
        names.index("The apps, as kind's e2e checks them")
        < canary
        < names.index("The restore drill")
    )
    assert steps[canary]["if"] == WITH_APPS_IF
    assert steps[canary]["run"].strip() == "scripts/canary-drill.sh"


def test_a_real_faults_alert_is_drilled_right_after_the_watchdog_apps_or_not() -> None:
    """PT-303: the chaos drill's alert reaches the Watchdog's receiver, so the step follows
    the Watchdog step (whose receiver it reads), runs apps or not (PT-316: whatever the
    steps before it did, as long as the cluster, the install and the apps check are fine),
    and 20 minutes."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    step = steps[names.index("Alertmanager delivers the Watchdog") + 1]
    assert step["name"] == "A real fault's alert reaches the receiver"
    assert step["run"].strip() == 'scripts/cloud-run.sh "$PROVIDER" alert-drill'
    assert step["if"] == ANY_RUN_IF
    assert step["timeout-minutes"] == 20


def test_the_watchdog_check_waits_for_the_service_account_before_its_pod(tmp_path: Path) -> None:
    """PT-415: Kubernetes makes a new namespace's default service account a moment later, and
    EKS run 52505450928 failed with `serviceaccount "default" not found`. The fake kubectl
    refuses the pod's apply until that account was waited for."""
    calls, waited = tmp_path / "calls", tmp_path / "waited"
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        '  "create namespace "*) echo "kind: Namespace" ;;\n'
        f'  *" wait "*"serviceaccount/default"*) touch {waited} ;;\n'
        '  "apply -f "*)\n'
        f'    if grep -q \'"Pod"\' "$3" && [[ ! -f {waited} ]]; then\n'
        "      echo 'error: serviceaccount \"default\" not found' >&2\n"
        "      exit 1\n"
        "    fi ;;\n"
        '  *"wait pod/watchdog-probe"*) ;;\n'
        '  *"logs pod/watchdog-probe"*) echo "delivered probe Watchdog firing" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    kubectl.chmod(0o755)
    run = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail; sleep() { SECONDS=$((SECONDS + 100)); };"
            f" source {ROOT}/scripts/lib/e2e-checks.sh; watchdog_check",
        ],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    made = calls.read_text().splitlines()
    namespace, pod = [i for i, c in enumerate(made) if c.startswith("apply -f ")]
    (wait,) = [i for i, c in enumerate(made) if " wait " in c and "serviceaccount/default" in c]
    assert namespace < wait < pod


def test_the_netpol_probe_waits_for_the_service_account_before_its_pod(tmp_path: Path) -> None:
    """PT-415: the probe is a bare pod in a namespace just made, so the same race. The fake
    refuses the pod until the namespace's default service account was waited for."""
    waited, kubectl = tmp_path / "waited", tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '  *"get service"*\'"http"\'*) echo 80 ;;\n'
        '  *"get service"*\'"metrics"\'*) echo 9090 ;;\n'
        '  "create namespace "*) echo "kind: Namespace" ;;\n'
        '  "apply -f -") cat >/dev/null ;;\n'
        f'  *" wait "*"serviceaccount/default"*) touch {waited} ;;\n'
        '  *" run probe-"*)\n'
        f"    if [[ ! -f {waited} ]]; then\n"
        "      echo 'error: serviceaccount \"default\" not found' >&2\n"
        "      exit 1\n"
        "    fi\n"
        '    printf "80 open\\n9090 closed timed out\\n" ;;\n'
        '  *"get networkpolicy"*) echo \'{"items": []}\' ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    kubectl.chmod(0o755)
    run = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail; source {ROOT}/scripts/lib/e2e-checks.sh;"
            " netpol_probe app-staging app",
        ],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr


RULES = ROOT / "deploy/argocd/platform/files/external-secrets-rules.yaml"


def _alert_drill(
    tmp_path: Path, rules: dict[str, Any], extra: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    """scripts/lib/alert-drill.sh's alert_drill against a fake kubectl, the only one on PATH
    (with a fake KUBECONFIG): the receiver pod is there, `external-secrets`'s PrometheusRule
    holds `rules`, `apply -f` copies its file to tmp_path/applied.json, anything else fails
    unless a `case` line in `extra` answers it.
    `sleep` is a function that moves SECONDS on, so the 180 s wait for the rule to load ends
    at once. Returns the run, the kubectl calls, and the applied file."""
    live = {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"name": "external-secrets", "namespace": "external-secrets"},
        "spec": rules,
    }
    (tmp_path / "live.json").write_text(json.dumps(live))
    calls, applied = tmp_path / "calls", tmp_path / "applied.json"
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        '  "-n watchdog-probe get pod/watchdog-probe") ;;\n'
        '  "-n external-secrets get prometheusrule external-secrets -o json")'
        f" cat {tmp_path}/live.json ;;\n"
        f'  "apply -f "*) cp "$3" {applied} ;;\n'
        f"{extra}"
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    kubectl.chmod(0o755)
    run = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail; sleep() { SECONDS=$((SECONDS + 100)); };"
            f" source {ROOT}/scripts/lib/e2e-checks.sh; source {ROOT}/scripts/lib/alert-drill.sh;"
            " alert_drill",
        ],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return run, calls.read_text().splitlines() if calls.exists() else [], applied


def test_the_alert_drill_copies_the_rule_and_routes_it_to_the_receiver(tmp_path: Path) -> None:
    """PT-303: the drilled rule is the live one, its expression, labels and annotations as
    Argo CD synced them, only `for` 1m and only ExternalSecretsDown; the route sends that
    alert to the Watchdog's receiver, resolved too."""
    rules = yaml.safe_load(RULES.read_text())
    run, _, applied = _alert_drill(tmp_path, rules)
    assert run.returncode == 1  # the fake kubectl has no Prometheus: it dies after the apply
    assert "the rule or the route not loaded after 180s" in run.stderr
    rule, route = json.loads(applied.read_text())["items"]
    source = next(r for r in rules["groups"][0]["rules"] if r["alert"] == "ExternalSecretsDown")
    assert source["for"] == "10m"
    assert (rule["kind"], rule["metadata"]) == (
        "PrometheusRule",
        {"name": "alert-drill", "namespace": "external-secrets"},
    )
    (group,) = rule["spec"]["groups"]
    assert group["rules"] == [{**source, "for": "1m"}]
    assert (route["kind"], route["metadata"]) == (
        "AlertmanagerConfig",
        {"name": "alert-drill-probe", "namespace": "monitoring"},
    )
    assert route["spec"]["route"]["matchers"] == [
        {"name": "alertname", "value": "ExternalSecretsDown", "matchType": "="}
    ]
    receiver = next(
        r for r in route["spec"]["receivers"] if r["name"] == route["spec"]["route"]["receiver"]
    )
    assert receiver["webhookConfigs"] == [
        {"url": "http://watchdog-probe.watchdog-probe.svc:8080/", "sendResolved": True}
    ]


def test_the_alert_drill_fails_before_applying_when_the_live_rule_lacks_the_alert(
    tmp_path: Path,
) -> None:
    rules = yaml.safe_load(RULES.read_text())
    rules["groups"][0]["rules"] = [
        r for r in rules["groups"][0]["rules"] if r["alert"] != "ExternalSecretsDown"
    ]
    run, calls, applied = _alert_drill(tmp_path, rules)
    assert run.returncode == 1
    assert (
        "alert drill: no rule ExternalSecretsDown in external-secrets/external-secrets"
        in run.stderr
    )
    assert not applied.exists()
    assert not [c for c in calls if c.startswith("apply")]
    # PT-316: it made no Job and no NetworkPolicy, so its cleanup deletes neither
    assert not [c for c in calls if " delete " in f" {c} " and ("job" in c or "networkpolicy" in c)]


# What a kubectl answers once the rule and the route are loaded and the chaos Job has run and
# failed: the rules and the Alertmanager's status, the CronJob's Job as JSON, the Job's
# `.status` as 0 succeeded, 1 failed, and a log whose first FAIL: line is the reason.
JOB_FAILED = (
    '  *"get --raw "*"rules?type=alert"*)'
    ' echo \'{"data":{"groups":[{"name":"alert-drill"}]}}\' ;;\n'
    '  *"get --raw "*"alertmanager"*)'
    ' echo \'{"config":{"original":"alert-drill-probe"}}\' ;;\n'
    '  *"create job "*"--dry-run=client"*)'
    ' echo \'{"spec":{"template":{"spec":{"containers":[{"env":[]}]}}}}\' ;;\n'
    '  "create -f "*) ;;\n'
    '  *"get job alert-drill-"*) echo "/1" ;;\n'
    '  *"logs job/alert-drill-"*) echo "FAIL: the controller never came back" ;;\n'
    '  *" delete "*) ;;\n'
)


def test_a_failed_alert_drill_deletes_its_job_and_the_policy_it_cut(tmp_path: Path) -> None:
    """PT-316: the chaos Job cuts External Secrets' scrape with a NetworkPolicy and deletes its
    pod; one that fails leaves both for the drills after it. The cleanup that already removes
    the rule and the route removes the Job (by the name it was given) and the policy too."""
    run, calls, _ = _alert_drill(tmp_path, yaml.safe_load(RULES.read_text()), extra=JOB_FAILED)
    assert run.returncode == 1
    assert "alert drill: the chaos drill failed: FAIL: the controller never came back" in run.stderr
    (job,) = {m[1] for c in calls if (m := re.search(r"get job (alert-drill-\d+) ", c))}
    assert _deleted(calls, "monitoring", job, "job")
    assert _deleted(calls, "external-secrets", "chaos-drill", "networkpolicy")
    assert _deleted(calls, "external-secrets", "alert-drill", "prometheusrule")
    assert _deleted(calls, "monitoring", "alert-drill-probe", "alertmanagerconfig")


def test_a_refused_slack_sends_alert_is_drilled_right_after_the_real_faults() -> None:
    """PT-340: the Slack-refusal drill follows the alert drill (it reads the same receiver),
    runs apps or not under the same `if`, and 12 minutes."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    step = steps[names.index("A real fault's alert reaches the receiver") + 1]
    assert step["name"] == "A refused Slack send's alert reaches the receiver"
    assert step["run"].strip() == 'scripts/cloud-run.sh "$PROVIDER" slack-drill'
    assert step["if"] == ANY_RUN_IF
    assert step["timeout-minutes"] == 12


FAILED_SENDS = "AlertmanagerFailedToSendAlerts"
SLACK_ALERT_RULES: dict[str, Any] = {
    "groups": [
        {
            "name": "alertmanager.rules",
            "rules": [
                {
                    "alert": FAILED_SENDS,
                    "annotations": {
                        "summary": "An Alertmanager instance failed to send notifications."
                    },
                    "expr": (
                        "(rate(alertmanager_notifications_failed_total"
                        '{job="kps-alertmanager",namespace="monitoring"}[15m])'
                        " / ignoring (reason) group_left"
                        " rate(alertmanager_notifications_total"
                        '{job="kps-alertmanager",namespace="monitoring"}[15m])) > 0.01'
                    ),
                    "for": "5m",
                    "labels": {"severity": "warning"},
                },
                {
                    "alert": "AlertmanagerClusterFailedToSendAlerts",
                    "expr": (
                        "min by (integration)"
                        " (rate(alertmanager_notifications_failed_total[15m])) > 0.01"
                    ),
                    "for": "5m",
                    "labels": {"severity": "critical"},
                },
            ],
        }
    ]
}
SLACK_LOGS = "  *\"logs --timestamps pod/watchdog-probe\"*) echo '{probe}' ;;\n"
SLACK_LOADED = (
    '  *"get --raw "*"api/v1/query?query="*) echo \'{"data":{"result":[]}}\' ;;\n'
    '  *"get --raw "*"rules?type=alert"*)'
    ' echo \'{"data":{"groups":[{"name":"slack-drill"}]}}\' ;;\n'
    '  *"get --raw "*"api/v2/status"*)'
    ' echo \'{"config":{"original":"slack-drill-probe"}}\' ;;\n'
    '  *"logs statefulset/"*) echo "level=error slack: invalid_auth" ;;\n'
    '  *" delete "*) ;;\n'
)


def _slack_drill(
    tmp_path: Path, rules: dict[str, Any], extra: str = "", curl_code: str = "200"
) -> tuple[subprocess.CompletedProcess[str], list[str], Path, list[list[dict[str, Any]]]]:
    """scripts/lib/alert-drill.sh's slack_drill against a fake kubectl, as _alert_drill's:
    `monitoring/kps-alertmanager.rules` holds `rules`, `apply -f` copies its file to
    tmp_path/applied.json, `extra` (`case` lines; {posted} is the file the alerts posted
    to Alertmanager are appended to, one JSON array a line) answers the rest. PT-340: a fake
    curl (the posts go through a port-forward; kubectl's raw POST got UnsupportedMediaType on
    the real runs) writes each call's argv, tab-separated and without the body after `-d`, to
    tmp_path/curl-calls, a `curl` line to the kubectl calls, and prints `curl_code`; the body
    is appended to the posted file only when that is 200. Returns the run, the kubectl calls,
    the applied file and the alert lists posted, in order."""
    live = {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"name": "kps-alertmanager.rules", "namespace": "monitoring"},
        "spec": rules,
    }
    (tmp_path / "live.json").write_text(json.dumps(live))
    calls, applied, posted = tmp_path / "calls", tmp_path / "applied.json", tmp_path / "posted"
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        '  "-n watchdog-probe get pod/watchdog-probe") ;;\n'
        '  "-n monitoring get prometheusrule kps-alertmanager.rules -o json")'
        f" cat {tmp_path}/live.json ;;\n"
        f'  "apply -f "*) cp "$3" {applied} ;;\n'
        '  "-n monitoring port-forward service/kps-alertmanager 19093:9093") ;;\n'
        f"{extra.replace('{posted}', str(posted))}"
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    kubectl.chmod(0o755)
    curl = tmp_path / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        "args=()\n"
        'while [ $# -gt 0 ]; do args+=("$1"); [ "$1" = -d ] && { body=$2; shift; }; shift; done\n'
        # As a real one, it gets through only once the forward, started in the background, is up.
        f"for _ in $(seq 100); do grep -q port-forward {calls} && break; sleep 0.05; done\n"
        f"echo curl >>{calls}\n"
        f"(IFS=$'\\t'; echo \"${{args[*]}}\") >>{tmp_path}/curl-calls\n"
        f'[ "{curl_code}" = 200 ] && echo "$body" | jq -c . >>{posted}\n'
        f"printf %s {curl_code}\n"
    )
    curl.chmod(0o755)
    run = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail; sleep() { SECONDS=$((SECONDS + 100)); };"
            f" source {ROOT}/scripts/lib/e2e-checks.sh; source {ROOT}/scripts/lib/alert-drill.sh;"
            " slack_drill",
        ],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    lists = [json.loads(ln) for ln in posted.read_text().splitlines()] if posted.exists() else []
    return (
        run,
        calls.read_text().splitlines() if calls.exists() else [],
        applied,
        lists,
    )


def _ends_at(alerts: list[dict[str, Any]]) -> datetime:
    (alert,) = alerts
    return datetime.fromisoformat(alert["endsAt"])


def test_the_slack_drill_copies_the_failed_send_rule_and_routes_refusals_to_the_receiver(
    tmp_path: Path,
) -> None:
    """PT-340: the drilled rule is the live AlertmanagerFailedToSendAlerts (expression, labels,
    annotations), only `for` 1m; the route takes it for Slack sends refused (clientError)
    only, to the Watchdog's receiver. The fake Prometheus has no rule loaded: it dies there."""
    run, _, applied, _ = _slack_drill(
        tmp_path,
        SLACK_ALERT_RULES,
        SLACK_LOADED.replace(
            '  *"get --raw "*"rules?type=alert"*)'
            ' echo \'{"data":{"groups":[{"name":"slack-drill"}]}}\' ;;\n',
            "",
        ),
    )
    assert run.returncode == 1
    assert "the rule or the route not loaded after 180s" in run.stderr
    rule, route = json.loads(applied.read_text())["items"]
    source = SLACK_ALERT_RULES["groups"][0]["rules"][0]
    assert source["for"] == "5m"
    assert (rule["kind"], rule["metadata"]) == (
        "PrometheusRule",
        {"name": "slack-drill", "namespace": "monitoring"},
    )
    (group,) = rule["spec"]["groups"]
    assert group["rules"] == [{**source, "for": "1m"}]
    assert (route["kind"], route["metadata"]) == (
        "AlertmanagerConfig",
        {"name": "slack-drill-probe", "namespace": "monitoring"},
    )
    assert route["spec"]["route"]["matchers"] == [
        {"name": "alertname", "value": FAILED_SENDS, "matchType": "="},
        {"name": "integration", "value": "slack", "matchType": "="},
        {"name": "reason", "value": "clientError", "matchType": "="},
    ]
    receiver = next(
        r for r in route["spec"]["receivers"] if r["name"] == route["spec"]["route"]["receiver"]
    )
    assert [w["url"] for w in receiver["webhookConfigs"]] == [
        "http://watchdog-probe.watchdog-probe.svc:8080/"
    ]


def test_the_slack_drill_fails_before_applying_when_the_live_rules_lack_the_alert(
    tmp_path: Path,
) -> None:
    rules = {
        "groups": [
            {
                "name": "alertmanager.rules",
                "rules": [
                    r for r in SLACK_ALERT_RULES["groups"][0]["rules"] if r["alert"] != FAILED_SENDS
                ],
            }
        ]
    }
    run, calls, applied, posted = _slack_drill(tmp_path, rules, SLACK_LOADED)
    assert run.returncode == 1
    assert (
        "slack drill: no rule AlertmanagerFailedToSendAlerts in monitoring/kps-alertmanager.rules"
        in run.stderr
    )
    assert not applied.exists()
    assert not [c for c in calls if c.startswith("apply")]
    assert posted == []


def test_the_slack_drill_fails_when_slack_sends_were_refused_before_it(tmp_path: Path) -> None:
    """PT-340: a refusal that is not the drill's own would make its alert indistinguishable."""
    refused = SLACK_LOADED.replace(
        '{"data":{"result":[]}}', '{"data":{"result":[{"value":[0,"1"]}]}}'
    )
    run, _, applied, posted = _slack_drill(tmp_path, SLACK_ALERT_RULES, refused)
    assert run.returncode == 1
    assert "Slack sends refused before the drill" in run.stderr
    assert not applied.exists()
    assert posted == []


def test_the_slack_drill_posts_its_alert_waits_for_the_receiver_and_cleans_up(
    tmp_path: Path,
) -> None:
    """PT-340: the green path. The alert goes to Alertmanager ending in the future, the
    receiver's log shows the failed-send alert firing, and the cleanup resolves the alert
    (ends now) and deletes the rule and the route."""
    line = (
        f"2026-12-21T14:30:00Z delivered monitoring/slack-drill-probe/probe {FAILED_SENDS} firing"
    )
    run, calls, applied, posted = _slack_drill(
        tmp_path, SLACK_ALERT_RULES, SLACK_LOGS.format(probe=line) + SLACK_LOADED
    )
    assert run.returncode == 0, run.stderr
    assert applied.exists()
    assert (
        "ok   slack drill: Slack refused OncallDrillSlackRefused's sends, and"
        " AlertmanagerFailedToSendAlerts reached watchdog-probe's receiver at 2026-12-21T14:30:00Z"
    ) in run.stdout
    first, resolved = posted
    assert first[0]["labels"]["alertname"] == "OncallDrillSlackRefused"
    assert _ends_at(first) > datetime.now(UTC)
    assert resolved[0]["labels"]["alertname"] == "OncallDrillSlackRefused"
    assert _ends_at(resolved) <= datetime.now(UTC)
    assert _deleted(calls, "monitoring", "slack-drill", "prometheusrule")
    assert _deleted(calls, "monitoring", "slack-drill-probe", "alertmanagerconfig")


def test_the_slack_drill_posts_through_a_port_forward_with_curl(tmp_path: Path) -> None:
    """PT-340: kubectl's raw POST got UnsupportedMediaType from Alertmanager on the real
    runs. Each post is a JSON curl POST to a port-forward of kps-alertmanager, opened first."""
    line = (
        f"2026-12-21T14:30:00Z delivered monitoring/slack-drill-probe/probe {FAILED_SENDS} firing"
    )
    run, calls, _, posted = _slack_drill(
        tmp_path, SLACK_ALERT_RULES, SLACK_LOGS.format(probe=line) + SLACK_LOADED
    )
    assert run.returncode == 0, run.stderr
    assert len(posted) == 2
    forward = "-n monitoring port-forward service/kps-alertmanager 19093:9093"
    assert forward in calls
    assert calls.index(forward) < calls.index("curl")
    assert not [c for c in calls if "create --raw" in c]
    curls = [ln.split("\t") for ln in (tmp_path / "curl-calls").read_text().splitlines()]
    assert len(curls) >= 2
    for argv in curls:
        assert argv[argv.index("-X") + 1] == "POST"
        assert argv[argv.index("-H") + 1] == "Content-Type: application/json"
        assert argv[-1] == "http://127.0.0.1:19093/api/v2/alerts"


def test_a_slack_drill_whose_post_is_refused_fails_naming_the_answer_and_cleans_up(
    tmp_path: Path,
) -> None:
    """PT-340: Alertmanager never answers 200 (here 415): the drill fails naming that answer,
    not a bare kubectl error, and still deletes the rule and the route."""
    run, calls, _, posted = _slack_drill(tmp_path, SLACK_ALERT_RULES, SLACK_LOADED, curl_code="415")
    assert run.returncode == 1
    assert "slack drill" in run.stderr
    assert "415" in run.stderr
    assert posted == []
    assert _deleted(calls, "monitoring", "slack-drill", "prometheusrule")
    assert _deleted(calls, "monitoring", "slack-drill-probe", "alertmanagerconfig")


def test_a_slack_drill_whose_alert_never_arrives_fails_and_still_cleans_up(
    tmp_path: Path,
) -> None:
    run, calls, _, posted = _slack_drill(
        tmp_path, SLACK_ALERT_RULES, SLACK_LOGS.format(probe="") + SLACK_LOADED
    )
    assert run.returncode == 1
    assert "no AlertmanagerFailedToSendAlerts for refused Slack sends" in run.stderr
    assert len(posted) == 2
    assert _ends_at(posted[0]) > datetime.now(UTC)
    assert _ends_at(posted[1]) <= datetime.now(UTC)
    assert _deleted(calls, "monitoring", "slack-drill", "prometheusrule")
    assert _deleted(calls, "monitoring", "slack-drill-probe", "alertmanagerconfig")


def test_the_node_drill_runs_with_the_apps_after_the_restore_drill() -> None:
    """PT-301: a node drained mid-run, shortly-staging keeps answering and its database
    fails over: the run job's step that runs scripts/node-drill.sh, only when the run has apps."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    assert names.count("The node drill") == 1
    node = names.index("The node drill")
    assert names.index("The restore drill") < node
    assert steps[node]["if"] == WITH_APPS_IF
    assert steps[node]["run"].strip() == "scripts/node-drill.sh"


def test_the_steps_the_drills_condition_on_have_ids() -> None:
    """PT-316: the drills read these steps' outcomes, which need an id to be read by."""
    steps = {s["name"]: s for s in _run_steps() if "name" in s}
    assert steps["Create the cluster"]["id"] == "create"
    assert steps[INSTALL]["id"] == "install"
    assert steps[APPS_CHECK]["id"] == "apps"
    assert steps["The commit to upgrade from"]["id"] == "base"
    # PT-338: a red upgrade doesn't skip the apps' check; a failed install does
    assert steps[APPS_CHECK]["if"] == (
        "!cancelled() && inputs.apps && steps.install.outcome == 'success'"
    )


def _drill_steps() -> dict[str, dict[str, Any]]:
    """The drills of the run job by name; setup-uv, which has none, as "setup-uv"."""
    steps = _run_steps()
    names = [s.get("name", s.get("uses", "")) for s in steps]
    after = steps[names.index(APPS_CHECK) + 1 : names.index("Argo CD state (on failure)")]
    return {
        "setup-uv" if s.get("uses", "").startswith("astral-sh/setup-uv@") else s["name"]: s
        for s in after
    }


def test_each_drill_runs_whatever_the_drills_before_it_did() -> None:
    """PT-316: one drill's failure no longer hides the ones after it (a run showed only the
    first red drill). In this order, the node drill last, each with `if` naming only the
    cluster, the install and the apps check: never a drill, never success() or failure()."""
    drills = _drill_steps()
    assert list(drills) == [
        "Alertmanager delivers the Watchdog",
        "A real fault's alert reaches the receiver",
        "A refused Slack send's alert reaches the receiver",
        "The canary drill",
        "The sample limit drill",
        "setup-uv",
        "A new app's first deploy (new-app.py)",
        "The restore drill",
        "The node drill",
    ]
    for name, step in drills.items():
        want = (
            ANY_RUN_IF
            if name.startswith(("Alertmanager", "A real fault", "A refused"))
            else WITH_APPS_IF
        )
        assert step["if"] == want, name
        assert set(re.findall(r"steps\.(\w+)", step["if"])) <= {"create", "install", "apps"}, name
        assert not re.search(r"success\(\)|failure\(\)", step["if"]), name


def test_a_run_can_override_the_staging_replicas() -> None:
    """PT-316: a one-replica demo of the GKE run: the install step is handed the count."""
    declared = _workflow("cloud-run.yml")[True]["workflow_call"]["inputs"]  # type: ignore[index]
    assert declared["staging-replicas"]["type"] == "string"
    assert declared["staging-replicas"]["default"] == ""
    assert not declared["staging-replicas"].get("required")
    (install,) = [s for s in _run_steps() if s.get("name") == INSTALL]
    assert install["env"]["STAGING_REPLICAS"] == "${{ inputs.staging-replicas }}"


def test_a_dispatch_can_ask_for_staging_replicas_and_such_a_run_reports_nothing() -> None:
    """PT-316: only a dispatch has the input; the run passes it on, and a run with an override
    neither opens nor closes the "GKE e2e is red" issue."""
    workflow = _workflow("gke-e2e.yml")
    on = workflow[True]  # type: ignore[index]
    assert on["workflow_dispatch"]["inputs"]["staging_replicas"]["type"] == "string"
    assert on["workflow_dispatch"]["inputs"]["staging_replicas"]["default"] == ""
    assert workflow["jobs"]["gke"]["with"]["staging-replicas"] == "${{ inputs.staging_replicas }}"
    (report,) = [
        s
        for s in workflow["jobs"]["report"]["steps"]
        if s.get("name") == "Open, update or close the run's issue"
    ]
    assert report["if"] == (
        "inputs.staging_replicas == '' && inputs.upgrade_from == '' && (needs.gke.result"
        " == 'failure' || github.event_name != 'workflow_dispatch' || inputs.apps)"
    )


BASE = "The commit to upgrade from"
# PT-338: the upgrade runs when there is a base, on an install that succeeded.
UPGRADE_IF = "!cancelled() && steps.base.outputs.sha != '' && steps.install.outcome == 'success'"


def test_the_platform_is_installed_from_the_base_commit_and_its_own_installer() -> None:
    """PT-338: the base step comes before the install, which runs in the base's worktree (its
    own cluster.sh) and pins Argo CD to the base's commit; with no base both fall back to
    this checkout and this commit."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    assert names.count(BASE) == 1
    assert names.index(BASE) < names.index(INSTALL)
    assert steps[names.index(BASE)]["id"] == "base"
    install = steps[names.index(INSTALL)]
    assert install["working-directory"] == "${{ steps.base.outputs.dir }}"
    assert install["env"]["PLATFORM_REVISION"] == "${{ steps.base.outputs.sha || github.sha }}"
    assert install["run"].strip() == '"$GITHUB_WORKSPACE/scripts/cloud-run.sh" "$PROVIDER" install'


VALIDATION_ERROR = (
    'error: error validating "/tmp/tmp.dtAqLhdNSX.json": error validating data: Get'
    ' "https://X.gr7.us-east-2.eks.amazonaws.com/openapi/v2?timeout=32s": net/http: request'
    " canceled (Client.Timeout exceeded while awaiting headers); if you choose to ignore"
    " these errors, turn validation off with --validate=false"
)


def _install(
    tmp_path: Path, *errors: str, provider: str = "gke"
) -> tuple[subprocess.CompletedProcess[str], int]:
    """`scripts/cloud-run.sh <provider> install` in tmp_path, whose scripts/cluster.sh fails
    with each of `errors` on stderr in turn (exit 3), then succeeds. Returns the run and
    how many times cluster.sh was called (always `install`, from tmp_path)."""
    (tmp_path / "scripts").mkdir()
    for i, e in enumerate(errors):
        (tmp_path / f"error{i}").write_text(e + "\n")
    cluster = tmp_path / "scripts/cluster.sh"
    cluster.write_text(
        "#!/usr/bin/env bash\n"
        f"n=$(cat {tmp_path}/calls 2>/dev/null || echo 0); echo $((n + 1)) >{tmp_path}/calls\n"
        f'[[ "$*" == install && "$PWD" == {tmp_path} ]] || exit 99\n'
        "echo installing\n"
        f"if [[ -f {tmp_path}/error$n ]]; then cat {tmp_path}/error$n >&2; exit 3; fi\n"
    )
    cluster.chmod(0o755)
    fakes = tmp_path / "bin"  # never the real client: here it would reach the laptop's cluster
    fakes.mkdir()
    client = fakes / "kubectl"
    client.write_text(
        f'#!/usr/bin/env bash\necho "$* after $(cat {tmp_path}/calls 2>/dev/null || echo 0)"'
        f" >>{tmp_path}/client\n"
        f"if [[ -f {tmp_path}/no-answer ]]; then rm {tmp_path}/no-answer\n"
        "echo 'request canceled (Client.Timeout exceeded while awaiting headers)' >&2; exit 1; fi\n"
    )
    client.chmod(0o755)
    (fakes / "sleep").symlink_to("/usr/bin/true")
    run = subprocess.run(
        [ROOT / "scripts/cloud-run.sh", provider, "install"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{fakes}:{os.environ['PATH']}", "CONTEXT": "cloud"},
        capture_output=True,
        text=True,
        check=False,
    )
    calls = tmp_path / "calls"
    return run, int(calls.read_text()) if calls.exists() else 0


def test_an_install_adds_this_commit_s_priority_classes_before_the_base_s(tmp_path: Path) -> None:
    """PT-380: a base older than the classes installs none, and the apps' chart pins come from
    main: an app on a chart whose pods name one would have them all refused."""
    run, calls = _install(tmp_path)
    assert (run.returncode, calls) == (0, 1), run.stderr
    classes = ROOT / "deploy/platform/priority-classes/priority-classes.yaml"
    assert (tmp_path / "client").read_text().splitlines() == [
        f"--context cloud apply --validate=false -f {classes} after 0"
    ]


def test_the_priority_classes_are_applied_again_when_a_new_control_plane_times_out(
    tmp_path: Path,
) -> None:
    (tmp_path / "no-answer").touch()
    run, calls = _install(tmp_path)
    assert (run.returncode, calls) == (0, 1), run.stderr
    assert len((tmp_path / "client").read_text().splitlines()) == 2


def test_an_install_tries_again_once_after_kubectls_validation_timeout(tmp_path: Path) -> None:
    """PT-338: a base older than PT-315 doesn't retry kubectl's read of /openapi/v2, which
    times out on a new EKS control plane while the install's CRDs are made."""
    run, calls = _install(tmp_path, VALIDATION_ERROR)
    assert run.returncode == 0, run.stderr
    assert calls == 2
    assert run.stdout.count("installing") == 2
    (said,) = [ln for ln in run.stdout.splitlines() + run.stderr.splitlines() if "again" in ln]
    assert said.startswith("install: ")


def test_an_install_that_fails_any_other_way_is_not_tried_again(tmp_path: Path) -> None:
    run, calls = _install(
        tmp_path, 'error: the server doesn\'t have a resource type "applications"'
    )
    assert run.returncode == 3
    assert calls == 1
    assert "again" not in run.stdout + run.stderr


def test_an_install_that_already_recovered_its_own_retry_is_not_tried_again(tmp_path: Path) -> None:
    """A base from PT-315 on retries the validation read itself and prints so; the line names
    the error, but the install then failed for another reason: one call, no retry of ours."""
    recovered = (
        "argocd: install try 1: the API server didn't answer, again in 5 s: error: error"
        ' validating "/tmp/x.json": error validating data: Get "https://h/openapi/v2?timeout=32s":'
        " net/http: request canceled (Client.Timeout exceeded while awaiting headers)"
    )
    other = 'error: the server doesn\'t have a resource type "applications"'
    run, calls = _install(tmp_path, f"{recovered}\n{other}")
    assert run.returncode == 3
    assert calls == 1
    lines = run.stdout.splitlines() + run.stderr.splitlines()
    assert not [ln for ln in lines if ln.startswith("install: ")]


def test_an_install_that_times_out_validating_twice_fails_with_its_status(tmp_path: Path) -> None:
    run, calls = _install(tmp_path, VALIDATION_ERROR, VALIDATION_ERROR)
    assert run.returncode == 3
    assert calls == 2


def test_the_upgrade_runs_between_the_install_and_the_apps_check_on_this_commit() -> None:
    """PT-338: scripts/upgrade-drill.sh is given this commit; with a base, and only after an
    install that succeeded (so a failed install isn't an upgrade failure too), whatever the
    steps before it did; its own setup-uv has the same condition."""
    steps = _run_steps()
    names = [s.get("name", "") for s in steps]
    (upgrade,) = [s for s in steps if s.get("id") == "upgrade"]
    at = steps.index(upgrade)
    assert names.index(INSTALL) < at < names.index(APPS_CHECK)
    assert upgrade["name"] == "The upgrade from ${{ steps.base.outputs.sha }}"
    assert upgrade["if"] == UPGRADE_IF
    assert upgrade["run"].strip() == 'scripts/upgrade-drill.sh "$GITHUB_SHA"'
    assert upgrade["timeout-minutes"]
    assert steps[at - 1]["uses"].startswith("astral-sh/setup-uv@")
    assert steps[at - 1]["if"] == UPGRADE_IF


@pytest.mark.parametrize(("caller", "job"), [("gke-e2e.yml", "gke"), ("eks-e2e.yml", "eks")])
def test_both_callers_pass_the_upgrade_commit_and_a_run_with_one_reports_nothing(
    caller: str, job: str
) -> None:
    """PT-338: a dispatch's upgrade_from reaches cloud-run.yml as upgrade-from; the caller and
    the called workflow both grant `actions: read` (the called one can't have more than its
    caller) for the last green scheduled run; a run with upgrade_from isn't the profile's, so
    it neither opens nor closes the issue; a change to the drill's script runs the cloud run."""
    workflow = _workflow(caller)
    declared = workflow[True]["workflow_dispatch"]["inputs"]["upgrade_from"]  # type: ignore[index]
    assert (declared["type"], declared["default"]) == ("string", "")
    assert workflow["jobs"][job]["with"]["upgrade-from"] == "${{ inputs.upgrade_from }}"
    assert workflow["permissions"]["actions"] == "read"
    assert _workflow("cloud-run.yml")["permissions"]["actions"] == "read"
    called = _workflow("cloud-run.yml")[True]["workflow_call"]["inputs"]["upgrade-from"]  # type: ignore[index]
    assert (called["type"], called["default"]) == ("string", "")
    assert "scripts/upgrade-drill.sh" in workflow[True]["push"]["paths"]  # type: ignore[index]
    (report,) = [
        s
        for s in workflow["jobs"]["report"]["steps"]
        if s.get("name") == "Open, update or close the run's issue"
    ]
    assert "inputs.upgrade_from == ''" in report["if"]
    assert "inputs.staging_replicas == ''" in report["if"]


@pytest.mark.parametrize(("caller", "job"), [("gke-e2e.yml", "gke"), ("eks-e2e.yml", "eks")])
def test_both_callers_hand_the_cloud_run_the_ztest_run_and_never_wait_on_onboarding(
    caller: str, job: str
) -> None:
    """PT-341: with ZTEST_ONBOARDING on, cloud-run.yml gets the run's id and attempt, which
    end the ztest- app's name; off, nothing. The cloud run needs no job (a red onboarding
    must never skip it) and gets no secret."""
    called = _workflow(caller)["jobs"][job]
    assert called["with"].get("ztest-run") == (
        "${{ vars.ZTEST_ONBOARDING == 'on' && format('{0}{1}', github.run_id,"
        " github.run_attempt) || '' }}"
    )
    assert "needs" not in called
    assert "secrets" not in called


def _base(
    tmp_path: Path, *, upgrade_from: str = "", apps: str = "true", last_green: str = ""
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    """The run script of cloud-run.yml's base step, as the runner runs it (`bash -e -o
    pipefail`), with a fake gh whose last green scheduled run is `last_green` ("" for none)
    and a fake git. Returns the run, the $GITHUB_OUTPUT it wrote, and the gh and git calls."""
    (run,) = [s for s in _run_steps() if s.get("id") == "base"]
    script = tmp_path / "step.sh"
    script.write_text(run["run"])
    calls = tmp_path / "calls"
    for tool, answer in (("gh", f'echo "{last_green}"'), ("git", "")):
        (tmp_path / tool).write_text(f'#!/usr/bin/env bash\necho "{tool} $*" >>{calls}\n{answer}\n')
        (tmp_path / tool).chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    done = subprocess.run(
        ["bash", "-e", "-o", "pipefail", str(script)],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "PROVIDER": "gke",
            "GITHUB_SHA": "c" * 40,
            "GITHUB_WORKSPACE": "/work",
            "RUNNER_TEMP": f"{tmp_path}/runner",
            "GITHUB_OUTPUT": str(output),
            "FROM": upgrade_from,
            "APPS": apps,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    written = dict(ln.split("=", 1) for ln in output.read_text().splitlines())
    return done, written, calls.read_text().splitlines() if calls.exists() else []


def test_the_base_step_refuses_anything_but_a_full_commit_sha(tmp_path: Path) -> None:
    """PT-338: a branch name or a short SHA could move or be ambiguous; the run fails at once,
    before it asks GitHub for anything or makes a cluster."""
    for bad in ("main", "abc1234", "A" * 40):
        run, written, calls = _base(tmp_path, upgrade_from=bad)
        assert run.returncode == 1, bad
        assert "upgrade-from: not a full commit SHA" in run.stdout
        assert written == {}, bad
        assert calls == [], bad


@pytest.mark.parametrize(
    "kwargs",
    [
        {},  # no green scheduled run yet
        {"apps": "false", "last_green": "b" * 40},  # no apps: the drill probes shortly
        {"upgrade_from": "c" * 40},  # a base that is this commit upgrades nothing
        {"last_green": "c" * 40},
    ],
)
def test_without_a_different_base_the_platform_is_installed_fresh_from_this_checkout(
    tmp_path: Path, kwargs: dict[str, str]
) -> None:
    run, written, calls = _base(tmp_path, **kwargs)
    assert run.returncode == 0, run.stderr
    assert written == {"dir": "/work"}  # no sha: the upgrade steps are skipped
    assert not [c for c in calls if c.startswith("git")]
    if kwargs.get("apps") == "false":
        assert calls == []  # gh isn't even asked


def test_the_base_is_a_dispatchs_commit_else_the_last_green_scheduled_runs(tmp_path: Path) -> None:
    run, written, calls = _base(tmp_path, last_green="b" * 40)
    assert run.returncode == 0, run.stderr
    base = f"{tmp_path}/runner/base"
    assert written == {"sha": "b" * 40, "dir": base}
    (ask,) = [c for c in calls if c.startswith("gh")]
    assert "--workflow gke-e2e.yml --event schedule --status success" in ask
    assert f"git fetch --quiet --depth=1 origin {'b' * 40}" in calls
    assert f"git worktree add --quiet --detach {base} {'b' * 40}" in calls
    (tmp_path / "dispatch").mkdir()
    run, written, calls = _base(tmp_path / "dispatch", upgrade_from="a" * 40, last_green="b" * 40)
    assert written == {"sha": "a" * 40, "dir": f"{tmp_path}/dispatch/runner/base"}
    assert not [c for c in calls if c.startswith("gh")]


def _fake_drill_kubectl(tmp_path: Path, job: str, log: str) -> Path:
    """A kubectl for `drill`: dbcanary's base backup completed and WAL archiving, the drill's
    CronJob there, and its Job ending as `job` ("<succeeded>/<failed>") with `log`. Returns
    the file each call is written to."""
    kubectl = tmp_path / "kubectl"
    calls = tmp_path / "drill-calls"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        '  *"get backups.postgresql.cnpg.io -o"*) echo completed ;;\n'
        '  *"get cluster dbcanary-db -o"*) echo True ;;\n'
        '  *"get cronjob drill-dbcanary-ops"*) ;;\n'
        '  *"create job"*) ;;\n'
        f'  *"get job drill-dbcanary-ops-run"*) echo "{job}" ;;\n'
        f'  *"logs job/drill-dbcanary-ops-run"*) echo "{log}" ;;\n'
        "esac\n"
    )
    kubectl.chmod(0o755)
    return calls


def _deleted(calls: list[str], namespace: str, name: str, kind: str = "") -> bool:
    """Whether a recorded kubectl call is `-n <namespace> delete [<kind>] <name> ...`: the
    verb, the kind (when given) and the name as words, not the flags."""
    for call in calls:
        words = call.split()
        if (
            words[:3] == ["-n", namespace, "delete"]
            and name in words[3:]
            and (not kind or kind in words[3:])
        ):
            return True
    return False


DRILL = ("drill", "gs://p-backups-gh-1-1")
IN_BUCKET = {"storage ls": "gs://p-backups-gh-1-1/dbcanary-ops/dbcanary-db/x"}


def test_a_passing_drill_passes_and_says_what_it_restored(tmp_path: Path) -> None:
    _fake_drill_kubectl(tmp_path, "1/", "ok: dbcanary-ops/dbcanary-db restored in 70s")
    run, _ = _gke_run(tmp_path, *DRILL, listed=IN_BUCKET)
    assert run.returncode == 0, run.stderr
    assert "a base backup and WAL in gs://p-backups-gh-1-1/dbcanary-ops/dbcanary-db/" in run.stdout
    assert "restore drill of dbcanary-ops/dbcanary-db: ok:" in run.stdout


def test_a_failed_drill_fails_the_run_naming_the_database_and_why(tmp_path: Path) -> None:
    _fake_drill_kubectl(tmp_path, "/1", "restore-db: the copy never became healthy")
    run, _ = _gke_run(tmp_path, *DRILL, listed=IN_BUCKET)
    assert run.returncode == 1
    assert (
        "FAIL: restore drill of dbcanary-ops/dbcanary-db failed:"
        " restore-db: the copy never became healthy"
    ) in run.stderr
    assert "--- restore-drill ---" in run.stdout


def test_no_backup_in_the_bucket_fails_before_the_drill(tmp_path: Path) -> None:
    _fake_drill_kubectl(tmp_path, "1/", "ok")
    run, _ = _gke_run(tmp_path, *DRILL)
    assert run.returncode == 1
    assert "no base backup under gs://p-backups-gh-1-1/dbcanary-ops/dbcanary-db/base/" in run.stderr


RESTORE_DRILL_MADE = [
    "drill-dbcanary-ops-run",  # the Job
    "drill-dbcanary-ops",  # the Cluster the Job restored into
    "drill-dbcanary-ops-source",  # the ObjectStore it read the backup through
]


def test_a_failed_drill_deletes_what_it_made_in_restore_drill(tmp_path: Path) -> None:
    """PT-316: a drill that fails leaves its Job, its Cluster and its ObjectStore in
    restore-drill, for the drills after it to trip over: the failure removes them."""
    calls = _fake_drill_kubectl(tmp_path, "/1", "restore-db: the copy never became healthy")
    run, _ = _gke_run(tmp_path, *DRILL, listed=IN_BUCKET)
    assert run.returncode == 1
    assert "restore drill of dbcanary-ops/dbcanary-db failed" in run.stderr
    made = calls.read_text().splitlines()
    assert [c for c in made if c.startswith("-n restore-drill create job")]
    for name in RESTORE_DRILL_MADE:
        assert _deleted(made, "restore-drill", name), name


def test_a_drill_that_fails_before_its_job_has_nothing_to_delete(tmp_path: Path) -> None:
    calls = _fake_drill_kubectl(tmp_path, "1/", "ok")
    run, _ = _gke_run(tmp_path, *DRILL)  # no backup in the bucket
    assert run.returncode == 1
    assert not [c for c in calls.read_text().splitlines() if " delete " in f" {c} "]


def _fake_drain_kubectl(tmp_path: Path, installed: bool) -> Path:
    """A kubectl for `drain` on a cluster with nothing left to drain. `installed`: Argo CD's
    controllers and the Gateway API are there; without them, getting them finds nothing
    and acting on them fails, as on a cluster whose install died before Argo CD. Returns
    the file each call is written to."""
    calls = tmp_path / "kubectl-calls"
    missing = (
        ""
        if installed
        else '  *"scale "*) echo "argocd-application-controller not found" >&2; exit 1 ;;\n'
        '  *"delete gateways"*) echo "no resource type gateways" >&2; exit 1 ;;\n'
    )
    found = (
        '  *"get statefulset/argocd-application-controller"*)'
        " echo statefulset.apps/argocd-application-controller"
        " deployment.apps/argocd-applicationset-controller ;;\n"
        '  *"get crd gateways"*)'
        " echo customresourcedefinition/gateways.gateway.networking.k8s.io ;;\n"
        if installed
        else ""
    )
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        f"{missing}{found}"
        '  *"get svc -A -o json"*) echo \'{"items": []}\' ;;\n'
        "esac\n"
    )
    kubectl.chmod(0o755)
    return calls


def test_the_drain_passes_on_a_cluster_argo_cd_never_reached(tmp_path: Path) -> None:
    """PT-184: GKE run 48242299362's install died 40 s in, before Argo CD, and the drain
    failed scaling controllers that weren't there, so a teardown that left nothing read
    red. It stops only what is installed, then drains as always."""
    calls = _fake_drain_kubectl(tmp_path, installed=False)
    run, _ = _gke_run(tmp_path, "drain", "gh-1-1")
    assert run.returncode == 0, run.stderr
    assert "drained: no LoadBalancer Service, no PersistentVolume" in run.stdout
    made = calls.read_text()
    assert " scale " not in made
    assert "delete gateways" not in made


def test_the_drain_stops_argo_cd_and_deletes_the_gateways_when_installed(tmp_path: Path) -> None:
    calls = _fake_drain_kubectl(tmp_path, installed=True)
    run, _ = _gke_run(tmp_path, "drain", "gh-1-1")
    assert run.returncode == 0, run.stderr
    made = calls.read_text()
    assert (
        "-n argocd scale statefulset.apps/argocd-application-controller"
        " deployment.apps/argocd-applicationset-controller --replicas=0"
    ) in made
    assert "delete gateways.gateway.networking.k8s.io -A --all --wait=false" in made


LEFTOVERS = ("leftovers", "gh-1-1", "2026-11-21T00:00:00Z")


def test_nothing_left_passes(tmp_path: Path) -> None:
    run, _ = _gke_run(tmp_path, *LEFTOVERS)
    assert run.returncode == 0, run.stderr
    assert "run gh-1-1 left nothing" in run.stdout


def test_a_leftover_disk_fails_and_is_named(tmp_path: Path) -> None:
    run, _ = _gke_run(tmp_path, *LEFTOVERS, listed={"compute disks list": "pvc-0123"})
    assert run.returncode == 1
    assert "disk pvc-0123" in run.stdout
    assert "left 1 resources in GCP" in run.stderr


def test_a_refused_list_fails_the_leftovers_rather_than_reading_as_nothing_left(
    tmp_path: Path,
) -> None:
    run, _ = _gke_run(tmp_path, *LEFTOVERS, refused="compute addresses list")
    assert run.returncode != 0
    assert "left nothing" not in run.stdout


DISK = "https://www.googleapis.com/compute/v1/projects/p/zones/us-west1-b/disks/pvc-0123"


def test_the_reaper_deletes_what_a_run_left_and_goes_red(tmp_path: Path) -> None:
    listed = {
        "container clusters list": "platform-gh-1-1 us-west1-b",
        "compute disks list": DISK,
        "storage objects list": "gke/gh-1-1/default.tfstate|",
    }
    run, deletes = _gke_run(tmp_path, "reap", listed=listed)
    assert run.returncode == 1
    assert "reaped 2 resources" in run.stderr  # the state is dropped, not counted
    assert deletes == [
        "container clusters delete platform-gh-1-1 --location us-west1-b --quiet",
        f"compute disks delete {DISK} --quiet",
        "storage rm --quiet gs://p-tfstate/gke/gh-1-1/default.tfstate",
    ]


def test_a_run_that_left_only_its_state_is_green(tmp_path: Path) -> None:
    """Every run leaves its state, a clean teardown too (PT-202): its live version is
    deleted, an old version (one with a noncurrent_time) isn't, and the reap is green."""
    state = "gke/gh-4-1/default.tfstate|\ngke/gh-3-1/default.tfstate|2026-12-01T00:00:00+0000"
    run, deletes = _gke_run(tmp_path, "reap", listed={"storage objects list": state})
    assert run.returncode == 0, run.stderr
    assert "nothing older than" in run.stdout
    assert deletes == ["storage rm --quiet gs://p-tfstate/gke/gh-4-1/default.tfstate"]


def test_a_dry_run_deletes_nothing(tmp_path: Path) -> None:
    run, deletes = _gke_run(tmp_path, "reap", "--dry-run", listed={"compute disks list": DISK})
    assert run.returncode == 0, run.stderr
    assert f"reap disks {DISK}" in run.stdout
    assert deletes == []


def test_nothing_to_reap_is_green(tmp_path: Path) -> None:
    run, deletes = _gke_run(tmp_path, "reap")
    assert run.returncode == 0, run.stderr
    assert "nothing older than" in run.stdout
    assert deletes == []


def test_a_refused_list_fails_the_reap_rather_than_reading_as_empty(tmp_path: Path) -> None:
    run, _ = _gke_run(tmp_path, "reap", refused="compute addresses list")
    assert run.returncode != 0
    assert "nothing older than" not in run.stdout


def _gke_run_cost(
    tmp_path: Path, *args: str, dataset: bool = True, tables: str = "", labelled: int = 3
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """scripts/gke-run-cost.sh with a fake gcloud and bq: `dataset` is whether billing_export
    exists, `tables` what `bq ls` prints, `labelled` the run's rows with a run-id label.
    Returns the run and the bq commands given."""
    calls = tmp_path / "bq-calls"
    (tmp_path / "gcloud").write_text("#!/usr/bin/env bash\necho p\n")
    show = "" if dataset else "    exit 1 ;;\n"
    (tmp_path / "bq").write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>{calls}\ncase "$*" in\n'
        f'  *" show "*)\n{show}    ;;\n  *" ls "*) echo "{tables}" ;;\n'
        f'  *"COUNT(*)"*) printf "f0_\\n{labelled}\\n" ;;\nesac\n'
    )
    for tool in ("gcloud", "bq"):
        (tmp_path / tool).chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/gke-run-cost.sh", *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run, calls.read_text().splitlines() if calls.exists() else []


def test_the_cost_waits_quietly_for_the_dataset_and_the_export(tmp_path: Path) -> None:
    run, calls = _gke_run_cost(tmp_path, dataset=False)
    assert run.returncode == 0, run.stderr
    assert "No dataset billing_export in p" in run.stdout
    run, calls = _gke_run_cost(tmp_path)
    assert run.returncode == 0, run.stderr
    assert "No detailed usage cost export" in run.stdout
    assert not [c for c in calls if " query " in c]


def test_the_cost_of_a_given_run_is_queried_in_the_gcloud_project(tmp_path: Path) -> None:
    run, calls = _gke_run_cost(
        tmp_path, "gh-1-1", tables="gcp_billing_export_resource_v1_0X0X0X_0X0X0X_0X0X0X"
    )
    assert run.returncode == 0, run.stderr
    query = [c for c in calls if " query " in c]
    assert len(query) == 2
    assert all(q.startswith("--project_id=p --quiet query ") for q in query)
    assert all("--parameter=run::gh-1-1" in q for q in query)


def test_the_cost_says_so_when_no_run_is_in_the_export_yet(tmp_path: Path) -> None:
    tables = "gcp_billing_export_resource_v1_0X0X0X_0X0X0X_0X0X0X"
    run, calls = _gke_run_cost(tmp_path, "gh-1-1", tables=tables, labelled=0)
    assert run.returncode == 0, run.stderr
    assert "No gh-1-1 with a run-id label in billing_export yet" in run.stdout
    assert len([c for c in calls if " query " in c]) == 1
    run, _ = _gke_run_cost(tmp_path, tables=tables, labelled=0)
    assert "No run with a run-id label in billing_export yet" in run.stdout


def test_an_unknown_provider_is_refused(tmp_path: Path) -> None:
    """PT-152: a provider is a hooks file, scripts/cloud/<provider>.sh; none, no run."""
    run = subprocess.run(
        [ROOT / "scripts/cloud-run.sh", "nocloud", "check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 1
    assert "no scripts/cloud/nocloud.sh" in run.stderr


def test_nothing_of_gcp_is_left_outside_the_gke_hooks() -> None:
    """PT-152: the steps are the same for every cloud; gcloud lives in scripts/cloud/gke.sh."""
    for path in ("scripts/cloud-run.sh", "scripts/lib/e2e-checks.sh"):
        assert not re.search(r"gcloud|gs://|googleapis", (ROOT / path).read_text()), path
    # cloud-run.yml names a provider only to pick its setup action (`uses` takes no
    # expression); everything else in it is the same on every cloud.
    code = [
        ln.strip()
        for ln in (WORKFLOWS / "cloud-run.yml").read_text().lower().splitlines()
        if not ln.strip().startswith(("#", "description:"))
    ]
    assert [ln for ln in code if re.search(r"gke|gcp|gcloud|google", ln)] == [
        "- name: credentials and tools (gke)",
        "if: inputs.provider == 'gke'",
        "uses: ./.github/actions/setup-gke",
    ] * 2  # the run job's and the teardown job's


def test_the_gke_run_calls_the_cloud_run_with_the_gke_hooks() -> None:
    """PT-152: gke-e2e.yml holds when, one at a time, and the issue; cloud-run.yml the steps."""
    job = _workflow("gke-e2e.yml")["jobs"]["gke"]
    assert job["uses"] == "./.github/workflows/cloud-run.yml"
    assert job["with"]["provider"] == "gke"
    assert (ROOT / "scripts/cloud/gke.sh").exists()
    assert (ROOT / ".github/actions/setup-gke/action.yml").exists()


@pytest.mark.parametrize(
    ("version", "fails"),
    [
        ({"attributes": {"secret_data": None, "secret_data_wo_version": 1}}, False),
        ({"attributes": {"secret_data": "hunter2"}}, True),
    ],
)
def test_a_secret_value_in_the_state_fails_the_run(version: dict[str, Any], fails: bool) -> None:
    """PT-141: the run's secrets reach Secret Manager write-only; a value in the state fails."""
    state = {
        "resources": [{"type": "google_secret_manager_secret_version", "instances": [version]}]
    }
    run = subprocess.run(
        [ROOT / "scripts/cloud-run.sh", "gke", "no-secret-in-state"],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        check=False,
    )
    assert (run.returncode == 1) == fails, run.stderr


def test_a_merge_that_changes_what_the_run_tests_starts_one_at_a_time() -> None:
    """PT-139: a push to main on these paths runs it (the provider admits main, and only
    main); runs never overlap, the reaper and `leftovers` assume one at a time."""
    workflow = _workflow("gke-e2e.yml")
    on = workflow[True]  # type: ignore[index] # YAML 1.1 reads the key `on` as a boolean
    assert set(on) == {"schedule", "workflow_dispatch", "push"}
    assert on["push"]["branches"] == ["main"]
    paths = on["push"]["paths"]
    assert paths == [
        "infra/gcp/**",
        "deploy/profiles/gke/**",
        "scripts/cloud-run.sh",
        "scripts/canary-drill.sh",
        "scripts/sample-limit-drill.sh",
        "scripts/cloud-new-app.sh",
        "scripts/node-drill.sh",
        "scripts/upgrade-drill.sh",
        "scripts/cloud/gke.sh",
        "scripts/lib/e2e-checks.sh",
        "scripts/lib/alert-drill.sh",
        ".github/actions/setup-gke/**",
        ".github/workflows/cloud-run.yml",
        ".github/workflows/gke-e2e.yml",
    ]
    for path in paths:
        assert list(ROOT.glob(path.replace("**", "*"))), f"{path} matches nothing"
    assert workflow["concurrency"] == {"group": "gke-e2e", "cancel-in-progress": False}
    wif = (ROOT / "infra/gcp/foundation/wif.tf").read_text()
    assert "\"assertion.ref == 'refs/heads/main'\"" in wif
    assert "pull_request" not in wif


def test_the_gke_reaper_runs_after_each_gke_run_and_every_3_hours() -> None:
    """PT-203: GitHub drops most cron slots, so each GKE run's end starts a reap too; there
    `inputs` is empty, as on a schedule, so it deletes and reports (a dry run doesn't). It
    keeps the 3 hours: a cluster made by hand within them is not the run's."""
    workflow = _workflow("gke-reaper.yml")
    on = workflow[True]  # type: ignore[index]
    assert on["workflow_run"] == {"workflows": ["GKE e2e"], "types": ["completed"]}
    assert _workflow("gke-e2e.yml")["name"] == "GKE e2e"
    assert on["schedule"] == [{"cron": "23 */3 * * *"}]
    assert on["workflow_dispatch"]["inputs"]["dry-run"]["default"] is False
    (reap,) = [
        s for s in workflow["jobs"]["reap"]["steps"] if s.get("name") == "Reap what runs left"
    ]
    assert reap["env"]["DRY_RUN"] == "${{ inputs.dry-run }}"
    assert "REAP_AFTER_HOURS" not in reap["env"]
    assert workflow["jobs"]["report"]["if"].startswith("always() && !inputs.dry-run && ")
