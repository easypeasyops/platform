"""A new app's first deploy on a cloud run (PT-305): scripts/cloud-new-app.sh and the step of
.github/workflows/cloud-run.yml that runs it.

Nothing here calls a cluster, GitHub or the network. The script runs from a copy of the
repo's scripts in tmp_path (it writes nothing into the checkout), with fake kubectl, uv, gh,
curl, git and sleep on PATH, and a small yq shim: the real yq (mikefarah's) is on CI's
runner, not on every laptop, and the script uses only a few of its forms.
"""

import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_gke_run import WITH_APPS_IF

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = "scripts/cloud-new-app.sh"
STEP = "A new app's first deploy (new-app.py)"

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the script needs jq")


def _run_steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-run.yml").read_text())
    steps: list[dict[str, Any]] = workflow["jobs"]["run"]["steps"]
    return steps


def _problems(steps: list[dict[str, Any]]) -> list[str]:
    """What is wrong with where and how the run job runs the script; empty when right."""
    names = [s.get("name", "") for s in steps]
    if STEP not in names:
        return [f"no step {STEP!r}"]
    at = names.index(STEP)
    step = steps[at]
    problems = []
    if step.get("if") != WITH_APPS_IF:
        problems.append("not gated on the apps and the steps before it")
    if step.get("run") != SCRIPT:
        problems.append(f"does not run {SCRIPT}")
    if not step.get("timeout-minutes"):
        problems.append("no timeout")
    if not (
        names.index("Alertmanager delivers the Watchdog") < at < names.index("The restore drill")
    ):
        problems.append("not between the Watchdog and the restore drill")
    # its own, gated as it is: the upgrade's (PT-338) runs before and says nothing of apps
    if not any(
        "astral-sh/setup-uv@" in s.get("uses", "") and s.get("if") == WITH_APPS_IF
        for s in steps[:at]
    ):
        problems.append("no setup-uv before it")
    return problems


def test_the_new_app_step_runs_between_the_watchdog_and_the_drill_with_uv() -> None:
    """The step is gated on apps (the platform alone has no app to deploy), has a timeout so
    a stuck sync can't take the run job's 120 minutes, needs uv for new-app.py's inline
    script, and sits where the cluster is up and checked but before the drill ends the run."""
    assert _problems(_run_steps()) == []
    setup = [s for s in _run_steps() if "astral-sh/setup-uv@" in s.get("uses", "")]
    # the upgrade's (PT-338) first, gated on its base; then the app step's own, on the apps
    assert [s.get("if") for s in setup][1:] == [WITH_APPS_IF]
    assert len(setup) == 2
    steps = _run_steps()
    apps_check = [s.get("name") for s in steps].index("The apps, as kind's e2e checks them")
    assert steps.index(setup[0]) < apps_check < steps.index(setup[1])


def test_the_workflow_check_notices_a_missing_or_misplaced_step() -> None:
    """The check above would pass vacuously if _problems never found anything."""
    steps = _run_steps()
    assert _problems([s for s in steps if s.get("name") != STEP]) == [f"no step {STEP!r}"]
    assert _problems([s for s in steps if "setup-uv" not in s.get("uses", "")]) == [
        "no setup-uv before it"
    ]
    moved = copy.deepcopy(steps)
    names = [s.get("name", "") for s in moved]
    moved.append(moved.pop(names.index(STEP)))
    assert "not between the Watchdog and the restore drill" in _problems(moved)
    ungated = copy.deepcopy(steps)
    del ungated[names.index(STEP)]["if"]
    assert _problems(ungated) == ["not gated on the apps and the steps before it"]


def test_the_step_is_handed_the_ztest_run_without_a_secret_and_has_time_for_its_waits() -> None:
    """PT-341: the ztest- app's run number comes in as an input, so cloud-run.yml needs no
    secret and no `ztest` environment (drill-e2e.yml, with neither, keeps the --local path),
    and the step outlasts the script's waits: the branch 300 s, the sync 480 s, the front
    door 120 s."""
    text = (ROOT / ".github/workflows/cloud-run.yml").read_text()
    workflow = yaml.safe_load(text)
    declared = workflow[True]["workflow_call"]["inputs"].get("ztest-run", {})
    assert (declared.get("type"), declared.get("default")) == ("string", "")
    (step,) = [s for s in _run_steps() if s.get("name") == STEP]
    assert step["env"].get("ZTEST_RUN") == "${{ inputs.ztest-run }}"
    assert step["timeout-minutes"] * 60 >= 300 + 480 + 120
    assert not [ln for ln in text.splitlines() if "secrets." in ln.split("#")[0]]
    assert not [j for j in workflow["jobs"].values() if "environment" in j]
    assert "ZTEST_RUN" not in (ROOT / ".github/workflows/drill-e2e.yml").read_text()


def test_the_cloud_workflows_run_on_a_change_to_the_script() -> None:
    for name in ("gke-e2e.yml", "eks-e2e.yml"):
        workflow = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
        assert SCRIPT in workflow[True]["push"]["paths"], name


YQ = f'''#!{sys.executable}
"""The yq forms scripts/cloud-new-app.sh uses: `yq -r <path> <file>` for a dotted path
(with [] and [0]), and `yq -o json ea '<merge>' <files>`: every file's documents deep-merged
in order, as JSON."""
import json, sys, yaml

def merge(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return {{**a, **{{k: merge(a.get(k), v) if k in a else v for k, v in b.items()}}}}
    return b

def load(path):
    with open(path) as f:
        return yaml.safe_load(f)

args = sys.argv[1:]
if "ea" in args:
    files = args[args.index("ea") + 2:]
    merged = {{}}
    for f in files:
        merged = merge(merged, load(f) or {{}})
    print(json.dumps(merged))
else:
    expr, path = [a for a in args if a != "-r"]
    out = [load(path)]
    for part in expr.strip(".").replace("[]", ".[]").replace("[0]", ".[0]").split("."):
        if part == "[]":
            out = [x for o in out for x in o]
        elif part == "[0]":
            out = [out[0][0]]
        else:
            out = [o[part] for o in out]
    print(*out, sep="\\n")
'''

DIGEST = "sha256:" + "ab" * 32
CHART_DIGEST = "sha256:" + "cd" * 32
IMAGE = "sha256:" + "ef" * 32
SHA = "1234567890abcdef1234567890abcdef12345678"


def _appset(values_lines: str | None = None) -> str:
    """The apps ApplicationSet as `kubectl get applicationset apps -o json` has it on a
    cloud: apps/applicationset.yaml, its template patch with the platform chart's
    valuesObject line (the cluster's values, as JSON) added, or `values_lines` instead."""
    appset = yaml.safe_load((ROOT / "apps/applicationset.yaml").read_text())
    values = json.dumps({"otel": {"endpoint": "http://collector.traces:4317"}, "app": "{{ .app }}"})
    if values_lines is None:
        values_lines = f"      valuesObject: {values}\n"
    appset["spec"]["templatePatch"] += f"        helm:\n{values_lines}"
    return json.dumps(appset)


def _setup(tmp_path: Path, state: str, values_lines: str | None = None) -> dict[str, str]:
    """A copy of the scripts and platform.yaml (the script's ROOT) and the fake binaries.
    `state` is what the Application's sync/health reads."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / SCRIPT, repo / SCRIPT)
    shutil.copytree(ROOT / "scripts/lib", repo / "scripts/lib")
    shutil.copy(ROOT / "platform.yaml", repo / "platform.yaml")
    (repo / "scripts/new-app.py").write_text("")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (tmp_path / "appset.json").write_text(_appset(values_lines))
    checkout = tmp_path / "tmp/app-template"
    env_dir = repo / "apps/app-template/envs"
    fakes = {
        "yq": YQ,
        "git": f"#!/usr/bin/env bash\necho {SHA}\n",
        # create/staging: the env file in the platform checkout, the files it lists and the
        # front door host in the app's own checkout.
        "uv": f"""#!/usr/bin/env bash
echo "uv $*" >>{tmp_path}/calls
[[ "$*" == *" staging "* ]] || exit 0
mkdir -p {env_dir} {checkout}/values {checkout}/apps/app-template/deploy/envs
cat >{env_dir}/staging.yaml <<'EOF'
chart: {{version: 1.9.0, digest: {CHART_DIGEST}}}
values:
  files: [values/a.yaml, values/b.yaml]
EOF
cat >{checkout}/values/a.yaml <<'EOF'
replicas: 1
image: {{repository: r}}
otel: {{endpoint: http://old}}
EOF
echo 'replicas: 2' >{checkout}/values/b.yaml
cat >{checkout}/apps/app-template/deploy/envs/staging.yaml <<'EOF'
gateway:
  hostnames: [app-template.example.test]
EOF
""",
        "gh": f"""#!/usr/bin/env bash
echo "gh $*" >>{tmp_path}/calls
case "$*" in
  "release list"*) echo app-template/v1.2.3 ;;
  "release view"*) echo "image ghcr.io/o/app-template/app-template@{IMAGE}" ;;
esac
""",
        "curl": '#!/usr/bin/env bash\n[[ "$*" == *http_code* ]] && printf 200 || echo hello\n',
        "kubectl": f"""#!/usr/bin/env bash
echo "$*" >>{tmp_path}/kubectl-calls
case "$*" in
  *"get applicationset apps"*) cat {tmp_path}/appset.json ;;
  "apply -f -") cat >{tmp_path}/application.json ;;
  *"-n app-template-staging get httproute"*hostnames*) echo app-template.example.test ;;
  *"get application "*jsonpath*) echo {state} ;;
  *"get gateway front-door"*) echo 203.0.113.1 ;;
esac
""",
    }
    for name, text in fakes.items():
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    # A function beats any binary: sleep moves SECONDS, so the waits end without waiting.
    (tmp_path / "bashenv").write_text("sleep() { SECONDS=$((SECONDS + 10)); }\n")
    return {
        "PATH": f"{bin_}:{os.environ['PATH']}",
        "BASH_ENV": str(tmp_path / "bashenv"),
        "RUNNER_TEMP": str(tmp_path / "tmp"),
        "GH_TOKEN": "x",
    }


def _run(
    tmp_path: Path, state: str, values_lines: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = _setup(tmp_path, state, values_lines)
    return subprocess.run(
        [tmp_path / "repo" / SCRIPT],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


@needs_jq
def test_the_script_applies_the_apps_application_for_the_throwaway_app(tmp_path: Path) -> None:
    """The Application is the apps ApplicationSet's template as the cluster has it, filled in
    for app-template/staging, its sources the chart at the env file's digest with the env's
    values files merged inline (the image digest from the newest release, the cluster's own
    values on top) and the namespace baseline from this commit."""
    run = _run(tmp_path, "Synced/Healthy")
    assert run.returncode == 0, run.stderr + run.stdout
    app = json.loads((tmp_path / "application.json").read_text())
    assert app["metadata"]["name"] == "app-template-staging"
    assert app["metadata"]["namespace"] == "argocd"
    assert app["spec"]["project"] == "app-template"
    assert app["spec"]["destination"]["namespace"] == "app-template-staging"
    labels = app["spec"]["syncPolicy"]["managedNamespaceMetadata"]["labels"]
    assert labels["easypeasyops.github.io/app"] == "app-template"
    assert labels["easypeasyops.github.io/env"] == "staging"
    chart, baseline = app["spec"]["sources"]
    assert chart["repoURL"].endswith("/charts/service")
    assert chart["targetRevision"] == CHART_DIGEST
    assert chart["helm"]["releaseName"] == "app-template"
    assert chart["helm"]["valuesObject"] == {
        "replicas": 2,  # b.yaml over a.yaml
        "image": {"repository": "r", "digest": IMAGE},  # from the release's notes
        "otel": {"endpoint": "http://collector.traces:4317"},  # the cluster's, over a.yaml's
        "app": "app-template",  # its {{ .app }} filled
    }
    assert baseline["path"] == "deploy/app-namespace"
    assert baseline["targetRevision"] == SHA
    calls = (tmp_path / "calls").read_text()
    assert "uv run --script" in calls
    assert " create app-template --lang python --local" in calls
    assert "ok   Application app-template-staging: Synced, Healthy" in run.stdout
    assert "ok   http://app-template.example.test/ through the front door" in run.stdout


@needs_jq
def test_the_script_fails_naming_the_application_that_never_syncs(tmp_path: Path) -> None:
    """An Application stuck OutOfSync is the failure this step exists to catch: the run goes
    red naming it (the fake sleep ends the 480 s wait at once)."""
    run = _run(tmp_path, "OutOfSync/Healthy")
    assert run.returncode == 1
    assert "FAIL: app-template-staging isn't Synced and Healthy after 480s" in run.stderr


def _kubectl_calls(tmp_path: Path) -> list[str]:
    calls = tmp_path / "kubectl-calls"
    return calls.read_text().splitlines() if calls.exists() else []


def _deletes(calls: list[str], kind: str) -> list[int]:
    """The positions of the calls that delete the throwaway app's <kind>, without waiting."""
    return [
        i
        for i, call in enumerate(calls)
        if "delete" in call.split()
        and kind in call.split()
        and "app-template-staging" in call.split()
        and "--wait=false" in call.split()
    ]


@needs_jq
def test_a_failed_first_deploy_deletes_the_application_then_its_namespace(
    tmp_path: Path,
) -> None:
    """PT-316: an app that never syncs is left running in the cluster, for the drills after
    it to share the node with. Once its Application is applied, a failure deletes the
    Application first (so Argo CD can't sync it back), then the namespace."""
    run = _run(tmp_path, "OutOfSync/Healthy")
    assert run.returncode == 1
    calls = _kubectl_calls(tmp_path)
    (application,) = _deletes(calls, "application")
    (namespace,) = _deletes(calls, "namespace")
    assert "-n argocd" in calls[application]
    assert application < namespace


@needs_jq
def test_a_failure_before_the_application_is_applied_deletes_nothing(tmp_path: Path) -> None:
    """No app-template/v* release: the script stops before it made anything in the cluster."""
    env = _setup(tmp_path, "Synced/Healthy")
    (tmp_path / "bin/gh").write_text("#!/usr/bin/env bash\n")
    run = subprocess.run(
        [tmp_path / "repo" / SCRIPT],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 1
    assert "has no app-template/v* release" in run.stderr
    assert not [c for c in _kubectl_calls(tmp_path) if "delete" in c.split()]


def _conditional(named: str) -> str:
    """The valuesObject lines as the platform chart renders them on a cloud profile: one
    branch for `named`, the rest in the else (deploy/argocd/platform/templates/apps.yaml)."""
    return (
        f'            {{{{- if eq (printf "%s-%s" .app .env) "{named}" }}}}\n'
        '            valuesObject: {"database":{"cluster":{"instances":2}},'
        '"otel":{"endpoint":"http://named"},"replicaCount":2}\n'
        "            {{- else }}\n"
        '            valuesObject: {"otel":{"endpoint":"http://else"}}\n'
        "            {{- end }}\n"
    )


RUN_NUMBER = "522144594671"  # ZTEST_RUN: the run's id and attempt
ZTEST = f"ztest-20261228-{RUN_NUMBER}"
ZBRANCH = f"apps-{ZTEST}-staging"
ZHOST = f"{ZTEST}.example.test"


def _ztest_run(
    tmp_path: Path, state: str = "Synced/Healthy", *, onboarded: bool = True, late: int = 0
) -> subprocess.CompletedProcess[str]:
    """The script with ZTEST_RUN set, as a cloud run with onboarding on. The fake origin has
    other runs' branches and, when `onboarded`, this run's, listed from the `late`+1st
    ls-remote on. git's fetch and checkout bring apps/<app> into the script's checkout, and
    the fake cluster's apps ApplicationSet has what a live one has besides its spec."""
    env = _setup(tmp_path, state)
    repo = tmp_path / "repo"
    refs = [
        "refs/heads/apps-ztest-20261228-99999999991-staging",
        f"refs/heads/apps-{ZTEST}-prod",
    ]
    if onboarded:
        refs.append(f"refs/heads/{ZBRANCH}")
    (tmp_path / "refs").write_text("".join(f"{r}\n" for r in refs))
    live = json.loads((tmp_path / "appset.json").read_text())
    live["metadata"] |= {
        "uid": "u-1",
        "resourceVersion": "42",
        "annotations": {"argocd.argoproj.io/sync-wave": "2"},
    }
    live["status"] = {"conditions": []}
    (tmp_path / "appset.json").write_text(json.dumps(live))
    app_dir = repo / "apps" / ZTEST
    fakes = {
        "git": f"""#!/usr/bin/env bash
echo "$*" >>{tmp_path}/git-calls
case " $* " in
  *" ls-remote "*)
    n=$(cat {tmp_path}/polls 2>/dev/null || echo 0); echo $((n + 1)) >{tmp_path}/polls
    found="" pattern=${{!#}}
    if ((n >= {late})); then
      while read -r ref; do
        [[ $ref == $pattern ]] && {{ printf '%s\\t%s\\n' {SHA} "$ref"; found=1; }}
      done <{tmp_path}/refs
    fi
    [[ -n $found || " $* " != *" --exit-code "* ]] || exit 2 ;;
  *" fetch "*) echo "${{!#}}" >{tmp_path}/fetched ;;
  *" checkout "*)
    [[ "$*" == *"checkout FETCH_HEAD -- apps/{ZTEST}" ]] || exit 1
    grep -q "{ZBRANCH}" {tmp_path}/fetched || exit 1
    mkdir -p {app_dir}/envs
    echo "kind: AppProject" >{app_dir}/project.yaml
    printf 'app: {ZTEST}\\nenv: staging\\n' >{app_dir}/envs/staging.yaml ;;
  *) echo {SHA} ;;
esac
""",
        "kubectl": f"""#!/usr/bin/env bash
echo "$*" >>{tmp_path}/kubectl-calls
case "$*" in
  *"get applicationset apps"*) cat {tmp_path}/appset.json ;;
  *"apply -f -"*) cat >{tmp_path}/application.json ;;
  *"get application "*jsonpath*) echo {state} ;;
  *"get gateway front-door"*) echo 203.0.113.1 ;;
  *"get httproute"*jsonpath*hostnames*) [[ "$*" != *"-n {ZTEST}-staging "* ]] || echo {ZHOST} ;;
esac
""",
        "curl": (
            f'#!/usr/bin/env bash\necho "$*" >>{tmp_path}/curl-calls\n'
            '[[ "$*" == *http_code* ]] && printf 200 || echo hello\n'
        ),
    }
    for name, fake in fakes.items():
        (tmp_path / "bin" / name).write_text(fake)
    (tmp_path / "bashenv").write_text("sleep() { SECONDS=$((SECONDS + $1)); }\n")
    return subprocess.run(
        [repo / SCRIPT],
        cwd=repo,
        env={**os.environ, **env, "ZTEST_RUN": RUN_NUMBER},
        capture_output=True,
        text=True,
        check=False,
    )


@needs_jq
def test_a_ztest_run_gives_argo_cd_the_apps_branch_to_render(tmp_path: Path) -> None:
    """PT-341: with ZTEST_RUN the app is the onboard job's, found by its platform branch (here
    listed only on the third look). Argo CD itself makes the Application, from the app's repo:
    an ApplicationSet of the run's, the cluster's `apps` one reading that branch's env files
    of this app alone. Nothing is made here: no new-app.py, no gh."""
    run = _ztest_run(tmp_path, late=2)
    output = run.stderr + run.stdout
    assert run.returncode == 0, output
    assert not (tmp_path / "calls").exists(), (tmp_path / "calls").read_text()
    git = (tmp_path / "git-calls").read_text().splitlines()
    looks = [c for c in git if "ls-remote" in c.split()]
    assert len(looks) >= 3
    assert looks[0].split()[-2:] == ["origin", f"refs/heads/apps-ztest-*-{RUN_NUMBER}-staging"]
    kubectl = _kubectl_calls(tmp_path)
    applies = [c for c in kubectl if "apply" in c.split()]
    assert len(applies) == 2, applies
    assert applies[0].endswith(f"apps/{ZTEST}/project.yaml")
    assert applies[1].endswith("apply -f -")
    applied = yaml.safe_load((tmp_path / "application.json").read_text())
    cluster = json.loads((tmp_path / "appset.json").read_text())
    spec = copy.deepcopy(cluster["spec"])
    spec["generators"][0]["git"]["revision"] = ZBRANCH
    spec["generators"][0]["git"]["files"] = [{"path": f"apps/{ZTEST}/envs/*.yaml"}]
    assert applied == {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "ApplicationSet",
        "metadata": {"name": f"{ZTEST}-staging", "namespace": "argocd"},
        "spec": spec,
    }
    assert f"ok   Application {ZTEST}-staging: Synced, Healthy" in run.stdout
    curls = (tmp_path / "curl-calls").read_text()
    assert f"Host: {ZHOST}" in curls
    assert "http://203.0.113.1/" in curls


@needs_jq
def test_a_ztest_run_without_the_apps_branch_fails_having_touched_nothing(
    tmp_path: Path,
) -> None:
    """PT-341: onboarding failed or is stuck: after 300 s of looking every 10 s the step
    fails, naming the run and the job to read."""
    run = _ztest_run(tmp_path, onboarded=False)
    output = run.stderr + run.stdout
    assert run.returncode == 1, output
    fail = [ln for ln in run.stderr.splitlines() if ln.startswith("FAIL: ")]
    assert fail, output
    assert RUN_NUMBER in fail[0]
    assert "Onboard a ztest- app" in fail[0]
    looks = int((tmp_path / "polls").read_text())
    assert 30 <= looks <= 32
    assert not [c for c in _kubectl_calls(tmp_path) if {"apply", "delete"} & set(c.split())]
    assert not (tmp_path / "calls").exists()


@needs_jq
def test_a_failed_ztest_deploy_deletes_its_applicationset_application_and_namespace(
    tmp_path: Path,
) -> None:
    """PT-341: as PT-316, and the ApplicationSet first, or it makes the Application again."""
    run = _ztest_run(tmp_path, "OutOfSync/Healthy")
    output = run.stderr + run.stdout
    assert run.returncode == 1, output
    assert f"FAIL: {ZTEST}-staging isn't Synced and Healthy" in run.stderr, output
    deletes = [c.split() for c in _kubectl_calls(tmp_path) if "delete" in c.split()]
    kinds = [w[w.index("delete") + 1] for w in deletes]
    assert kinds == ["applicationset", "application", "namespace"]
    for words in deletes:
        assert f"{ZTEST}-staging" in words
        assert "--wait=false" in words
    assert all("argocd" in words for words in deletes[:2])


@needs_jq
@pytest.mark.parametrize(
    ("named", "endpoint", "from_branch"),
    [
        ("shortly-staging", "http://else", False),
        ("app-template-staging", "http://named", True),
    ],
)
def test_the_script_takes_the_valuesobject_branch_argo_cd_would_use(
    tmp_path: Path, named: str, endpoint: str, from_branch: bool
) -> None:
    """On the cloud profiles the template patch holds a valuesObject line per branch of a
    Go-template conditional: the script takes the branch naming app-template-staging, else
    the else branch, never both (two JSON documents break jq --argjson, GKE run 49922792253)."""
    run = _run(tmp_path, "Synced/Healthy", _conditional(named))
    assert run.returncode == 0, run.stderr + run.stdout
    app = json.loads((tmp_path / "application.json").read_text())
    values = app["spec"]["sources"][0]["helm"]["valuesObject"]
    assert values["otel"] == {"endpoint": endpoint}
    assert ("replicaCount" in values) is from_branch
    assert ("database" in values) is from_branch


@needs_jq
def test_the_script_dies_naming_a_valuesobject_that_is_not_json(tmp_path: Path) -> None:
    """A valuesObject that is not one JSON object stops the run at once, naming it, before
    anything is applied."""
    run = _run(tmp_path, "Synced/Healthy", "      valuesObject: {otel: {endpoint: x}}\n")
    assert run.returncode == 1
    fail = [line for line in run.stderr.splitlines() if line.startswith("FAIL:")]
    assert fail, run.stderr
    assert "valuesObject" in fail[0]
    assert not (tmp_path / "application.json").exists()
