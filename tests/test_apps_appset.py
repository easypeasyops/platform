"""The apps' ApplicationSet in the platform chart (components.apps; PT-119).

Rendered from files/applicationset.yaml as it is, so that where the apps root applied it
(apps/applicationset.yaml), Argo CD adopts the same object and no app's Application is
regenerated. A cluster's own values (cluster.api_server, cluster.bucket) reach every app as
its Application's valuesObject; kind passes none, and the object stays byte for byte.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_platform import ORG, REPO, _from_platform_yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "deploy/argocd/platform"
FILE = CHART / "files/applicationset.yaml"


def _appsets(*args: str) -> list[dict[str, Any]]:
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    out = subprocess.run(
        [
            "helm",
            "template",
            "platform",
            str(CHART),
            "--set",
            "arch=amd64",
            *_from_platform_yaml(),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d and d["kind"] == "ApplicationSet"]


def test_the_chart_s_copy_is_the_apps_root_s_file() -> None:
    assert FILE.read_bytes() == (ROOT / "apps/applicationset.yaml").read_bytes()


def test_off_by_default_and_on_it_is_the_file_as_it_is() -> None:
    assert _appsets() == []
    assert _appsets("--set", "components.apps=true") == [yaml.safe_load(FILE.read_text())]


def test_another_org_s_repo_and_chart_registry_replace_ours() -> None:
    """The ApplicationSet pulls from the chart's repoURL and the service chart from its org's
    registry (platform.yaml's, from cluster.sh: PT-275); nothing else in it changes."""
    org, repo = "acme-co", "https://github.com/acme-co/platform.git"
    sets = ("--set", "components.apps=true", "--set", f"org={org}", "--set", f"repoURL={repo}")
    (appset,) = _appsets(*sets)
    original = yaml.safe_load(FILE.read_text())
    assert appset["spec"]["generators"][0]["git"]["repoURL"] == repo
    patch, original_patch = (
        appset["spec"].pop("templatePatch"),
        original["spec"].pop("templatePatch"),
    )
    del appset["spec"]["generators"][0]["git"]["repoURL"]
    del original["spec"]["generators"][0]["git"]["repoURL"]
    assert appset == original
    assert patch == original_patch.replace(REPO, repo).replace(
        f"oci://ghcr.io/{ORG}/charts/service", f"oci://ghcr.io/{org}/charts/service"
    )
    assert f"- repoURL: oci://ghcr.io/{org}/charts/service" in patch
    assert f"- repoURL: {repo}" in patch


def test_a_cluster_s_values_reach_every_app_over_its_own() -> None:
    cluster = {
        "api_server": {"cidrs": ["10.0.0.2/32"], "port": 443},
        "bucket": {"url": "gs://b/", "endpoint": None, "credentials": "workloadIdentity"},
    }
    (appset,) = _appsets(
        "--set", "components.apps=true", "--set-json", f"cluster={json.dumps(cluster)}"
    )
    original = yaml.safe_load(FILE.read_text())
    patch = appset["spec"].pop("templatePatch")
    original_patch = original["spec"].pop("templatePatch")
    assert appset == original  # only the template patch differs
    (line,) = [line for line in patch.splitlines() if "valuesObject:" in line]
    assert patch.replace(line + "\n", "") == original_patch
    raw = line.split("valuesObject: ", 1)[1]
    # The ApplicationSet's own template fills these two; nothing else in it is a template.
    assert raw.count("{{") == 2
    filled = raw.replace("{{ .app }}", "aipostit").replace("{{ .env }}", "prod")
    assert json.loads(filled) == {
        "networkPolicy": {
            "apiServerTo": [{"ipBlock": {"cidr": "10.0.0.2/32"}}],
            "apiServerPort": 443,
        },
        "database": {
            "cluster": {
                "backup": {
                    "credentials": "workloadIdentity",
                    "destinationPath": "gs://b/aipostit-prod",
                }
            }
        },
    }


def test_suspended_apps_widen_the_off_condition_and_only_it() -> None:
    (appset,) = _appsets(
        "--set", "components.apps=true", "--set-json", 'suspendedApps=["deploybot-ops","a-b"]'
    )
    original = yaml.safe_load(FILE.read_text())
    patch = appset["spec"].pop("templatePatch")
    original_patch = original["spec"].pop("templatePatch")
    assert appset == original
    off = '{{- if and (hasKey . "enabled") (not .enabled) }}'
    widened = (
        '{{- if or (and (hasKey . "enabled") (not .enabled))'
        ' (has (printf "%s-%s" .app .env) (list "deploybot-ops" "a-b")) }}'
    )
    assert off in original_patch
    assert patch == original_patch.replace(off, widened)


@pytest.mark.parametrize("profile", ["gke", "eks"])
def test_the_cloud_profiles_suspend_deploybot_and_the_drill(profile: str) -> None:
    """deploybot's keys are loaded by hand into the laptop's store only, and a second Socket
    Mode connection would take the laptop bot's commands. oncall-drill's staging is broken on
    purpose by the laptop's drill: EKS run 49057741306 deployed the fault and went red
    (PT-241)."""
    values = yaml.safe_load((ROOT / f"deploy/profiles/{profile}/platform.yaml").read_text())
    assert values["suspendedApps"] == ["deploybot-ops", "oncall-drill-staging"]


CLUSTER = {
    "api_server": {"cidrs": ["10.0.0.2/32"], "port": 443},
    "bucket": {"url": "gs://b/", "endpoint": None, "credentials": "workloadIdentity"},
}
STAGING = {"replicaCount": 2, "database": {"cluster": {"instances": 2}}}
OTHER = {"resources": {"limits": {"memory": "1Gi"}}}


def _branches(patch: str) -> tuple[dict[str, Any], Any, str]:
    """The templatePatch's per-environment valuesObject branches: {env: values}, the else
    branch's values (None without one), and the patch with the whole if/end block removed."""
    lines = patch.splitlines(keepends=True)
    first = next(i for i, ln in enumerate(lines) if '(printf "%s-%s" .app .env) "' in ln)
    last = next(i for i in range(first, len(lines)) if lines[i].strip() == "{{- end }}")

    def values(line: str) -> Any:
        raw = line.split("valuesObject: ", 1)[1]
        return json.loads(raw.replace("{{ .app }}", "aipostit").replace("{{ .env }}", "prod"))

    by_env: dict[str, Any] = {}
    otherwise = None
    env = None
    for i in range(first, last):
        line = lines[i]
        if (m := re.search(r'\.app \.env\) "([^"]+)" \}\}', line)) is not None:
            env = m.group(1)
            assert line.strip().startswith("{{- if eq" if not by_env else "{{- else if eq")
        elif line.strip() == "{{- else }}":
            env = None
        elif "valuesObject: " in line:
            if env is None:
                otherwise = values(line)
            else:
                by_env[env] = values(line)
    return by_env, otherwise, "".join(lines[:first] + lines[last + 1 :])


def test_an_environment_s_own_values_go_over_the_cluster_s_in_its_branch() -> None:
    """PT-301: appValues names an environment (<app>-<env>); its Application's valuesObject is
    the cluster's values deep-merged with its own, every other environment's the cluster's
    only, and nothing else in the ApplicationSet changes."""
    appvalues = {"shortly-staging": STAGING, "other-prod": OTHER}
    (appset,) = _appsets(
        "--set",
        "components.apps=true",
        "--set-json",
        f"cluster={json.dumps(CLUSTER)}",
        "--set-json",
        f"appValues={json.dumps(appvalues)}",
    )
    original = yaml.safe_load(FILE.read_text())
    patch = appset["spec"].pop("templatePatch")
    original_patch = original["spec"].pop("templatePatch")
    assert appset == original
    by_env, otherwise, rest = _branches(patch)
    cluster_only: dict[str, Any] = {
        "networkPolicy": {
            "apiServerTo": [{"ipBlock": {"cidr": "10.0.0.2/32"}}],
            "apiServerPort": 443,
        },
        "database": {
            "cluster": {
                "backup": {
                    "credentials": "workloadIdentity",
                    "destinationPath": "gs://b/aipostit-prod",
                }
            }
        },
    }
    assert otherwise == cluster_only
    backup = cluster_only["database"]["cluster"]["backup"]
    assert by_env == {
        "shortly-staging": {
            **cluster_only,
            "replicaCount": 2,
            "database": {"cluster": {"backup": backup, "instances": 2}},
        },
        "other-prod": {**cluster_only, **OTHER},
    }
    assert rest == original_patch


def test_an_environment_s_values_without_the_cluster_s_have_a_branch_and_no_else() -> None:
    """With no cluster values there is no common valuesObject: only the named environment
    gets one, and the rest have none, as before."""
    (appset,) = _appsets(
        "--set",
        "components.apps=true",
        "--set-json",
        f"appValues={json.dumps({'shortly-staging': STAGING})}",
    )
    patch = appset["spec"]["templatePatch"]
    by_env, otherwise, rest = _branches(patch)
    assert by_env == {"shortly-staging": STAGING}
    assert otherwise is None
    assert "{{- else }}" not in patch
    assert patch.count("valuesObject: ") == 1
    assert rest == yaml.safe_load(FILE.read_text())["spec"]["templatePatch"]


@pytest.mark.parametrize("profile", ["gke", "eks"])
def test_the_cloud_profiles_run_shortly_s_staging_on_two_nodes(profile: str) -> None:
    """PT-301, the node drill: two replicas and two database instances for shortly's staging,
    and two proxies at the front door, so a drained node leaves each still answering."""
    values = yaml.safe_load((ROOT / f"deploy/profiles/{profile}/platform.yaml").read_text())
    assert values["appValues"]["shortly-staging"]["replicaCount"] == 2
    assert values["appValues"]["shortly-staging"]["database"]["cluster"]["instances"] == 2
    assert values["frontDoorReplicas"] == 2


def _values(path: str) -> dict[str, Any]:
    return yaml.safe_load((ROOT / path).read_text())  # type: ignore[no-any-return]


@pytest.mark.parametrize("profile", ["gke", "eks"])
def test_the_cloud_profiles_run_two_of_each_control_plane_part_with_a_budget(
    profile: str,
) -> None:
    """PT-302: Argo CD's server, repo server and ApplicationSet controller, Envoy Gateway's
    controller and Kyverno's admission controller are two, each with a PodDisruptionBudget of
    minAvailable 1, so the node drill's drain never takes the last one. Argo CD's application
    controller stays one: this one cluster goes to one shard, and dynamicClusterDistribution
    would make it a Deployment that the teardown and cluster.sh address as a StatefulSet."""
    argocd = _values(f"deploy/profiles/{profile}/argocd-values.yaml")
    for part in ("server", "repoServer", "applicationSet"):
        assert argocd[part]["replicas"] == 2, part
        assert argocd[part]["pdb"] == {"enabled": True, "minAvailable": 1}, part
    assert "controller" not in argocd
    assert _values("deploy/kind/argocd-values.yaml")["controller"]["replicas"] == 1

    envoy = _values(f"deploy/profiles/{profile}/envoy-gateway-values.yaml")
    assert envoy["deployment"]["replicas"] == 2
    assert envoy["podDisruptionBudget"]["minAvailable"] == 1

    # Kyverno has no profile file: kind's is used everywhere.
    admission = _values("deploy/kind/kyverno-values.yaml")["admissionController"]
    assert admission["replicas"] == 2
    assert admission["podDisruptionBudget"] == {"enabled": True, "minAvailable": 1}


def test_kind_keeps_one_of_each_for_argo_cd_and_envoy_gateway() -> None:
    """The laptop has no memory to spare: the two come only from the cloud profiles."""
    argocd = _values("deploy/kind/argocd-values.yaml")
    for part in ("server", "repoServer", "applicationSet"):
        assert argocd[part]["replicas"] == 1, part
    assert _values("deploy/kind/envoy-gateway-values.yaml")["deployment"]["replicas"] == 1


def test_where_traces_run_every_app_sends_to_the_collector() -> None:
    """PT-174: with components.traces, every app's otel.endpoint is the collector's OTLP/HTTP
    Service, as its values and the traces path's NetworkPolicy name it; without, none."""
    (appset,) = _appsets("--set", "components.apps=true", "--set", "components.traces=true")
    (line,) = [
        line for line in appset["spec"]["templatePatch"].splitlines() if "valuesObject:" in line
    ]
    endpoint = json.loads(line.split("valuesObject: ", 1)[1])["otel"]["endpoint"]
    collector = yaml.safe_load((ROOT / "deploy/kind/trace-collector-values.yaml").read_text())
    policies = list(
        yaml.safe_load_all((ROOT / "deploy/kind/traces-network-policies.yaml").read_text())
    )
    (policy,) = [p for p in policies if p["metadata"]["name"] == collector["fullnameOverride"]]
    namespace = policy["metadata"]["namespace"]
    assert endpoint == f"http://{collector['fullnameOverride']}.{namespace}.svc:4318"
    assert 4318 in {p["port"] for p in policy["spec"]["ingress"][0]["ports"]}
    (off,) = _appsets("--set", "components.apps=true")
    assert "valuesObject: " not in off["spec"]["templatePatch"]
