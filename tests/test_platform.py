"""The platform under Argo CD (deploy/argocd/platform/, links DESIGN: GitOps with Argo CD).

The chart renders the child Applications; these checks hold for every way it is rendered:
  - every chart is pulled by digest, from a registry the platform project allows
  - every git source deploys the revision the root asks for, from this repository
  - the children stay inside the platform project's namespaces, sync in the right waves,
    and orphan (not delete) their resources if the Application goes
  - the vendored metrics-server manifest is byte for byte the one that was pinned
and (integration) each chart's version still resolves to the digest pinned for it.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests import test_verify_image

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "deploy/argocd/platform"
VALUES = yaml.safe_load((CHART / "values.yaml").read_text())
NODE_EXPORTER = yaml.safe_load((ROOT / "deploy/kind/node-exporter-values.yaml").read_text())
PROJECT = yaml.safe_load((ROOT / "deploy/argocd/platform-project.yaml").read_text())["spec"]
_GITHUB = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]
REPO = f"https://github.com/{_GITHUB['org']}/{_GITHUB['repo']}.git"
# What scripts/cluster.sh's root_params passes from platform.yaml: the charts have no default
# for either, so every render passes them (PT-281).
ORG = _GITHUB["org"]
FROM_PLATFORM_YAML = (f"org={ORG}", f"repoURL={REPO}")
# Need a slow chart running, not just its CRDs: the policies and the canary (Kyverno's webhook),
# the chaos drill (Alertmanager).
WAVE_1 = {"kyverno-policies", "provenance-canary", "chaos-drill"}
# wave -2: the AppProject the children are checked against, the classes their pods name
WAVE_FIRST = {"platform-project", "priority-classes"}
WAVE_BEFORE = {"external-secrets", "cert-manager"}  # wave -1: wave 0 needs their Secrets


def _from_platform_yaml() -> list[str]:
    return [a for s in FROM_PLATFORM_YAML for a in ("--set", s)]


def _render(*sets: str) -> list[dict[str, Any]]:
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    args = [
        arg
        for s in ("arch=amd64", "revision=0123abc", *FROM_PLATFORM_YAML, *sets)
        for arg in ("--set", s)
    ]
    out = subprocess.run(
        ["helm", "template", "platform", str(CHART), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d and d["kind"] == "Application"]


@pytest.mark.parametrize(("chart", "missing"), [("platform", "org"), ("root", "repoURL")])
def test_a_render_without_platform_yaml_s_values_fails_naming_it(chart: str, missing: str) -> None:
    """No default of ours stands in for a value cluster.sh didn't pass (PT-281). The root's is
    git's own while the bootstrap manages itself (PT-352), so it's asked with that off."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    out = subprocess.run(
        [
            "helm",
            "template",
            "x",
            str(ROOT / f"deploy/argocd/{chart}"),
            "--set",
            "arch=amd64",
            "--set",
            "selfManaged=false",
        ],
        capture_output=True,
        text=True,
    )
    assert out.returncode != 0
    assert f"{missing}: none set" in out.stderr
    assert "platform.yaml" in out.stderr


ALL_ON = ("components.argocd=true", "components.traces=true")
ALL_OFF = (
    "components.monitoring=false",
    "components.policies=false",
    "components.backups=false",
    "components.metricsServer=false",
    "components.headlamp=false",
)
# A create step that hands the load balancer controller's values (EKS, PT-157).
WITH_LBC = (*ALL_ON, "cluster.load_balancer_controller.clusterName=platform-run")


def _sources(app: dict[str, Any]) -> list[dict[str, Any]]:
    spec = app["spec"]
    return spec.get("sources") or [spec["source"]]


@pytest.mark.parametrize(
    "sets", [ALL_ON, ALL_OFF, WITH_LBC], ids=["all", "minimal", "load-balancer-controller"]
)
def test_children_are_pinned_and_stay_in_the_platform_project(sets: tuple[str, ...]) -> None:
    allowed_repos = set(PROJECT["sourceRepos"])
    allowed_ns = {d["namespace"] for d in PROJECT["destinations"]}
    for app in _render(*sets):
        name = app["metadata"]["name"]
        assert app["kind"] == "Application"
        assert app["metadata"]["namespace"] == "argocd"
        assert app["spec"]["project"] == "platform", name
        assert app["spec"]["destination"]["namespace"] in allowed_ns, name
        # Orphan, don't cascade: a deleted Application must not take the platform with it.
        assert "finalizers" not in app["metadata"], name
        sync = app["spec"]["syncPolicy"]
        assert sync["automated"] == {"prune": True, "selfHeal": True}, name
        assert "ServerSideApply=true" in sync["syncOptions"], name
        for source in _sources(app):
            assert source["repoURL"] in allowed_repos, (name, source["repoURL"])
            if source["repoURL"] == REPO:
                assert source["targetRevision"] == "0123abc", name  # the root's revision
            elif source["repoURL"].startswith("https://"):
                # A chart only in an HTTP repository: by the version values.yaml pins with
                # the .tgz's digest from the repository's index (checked below).
                (pin,) = [c for c in VALUES["charts"].values() if c["repo"] == source["repoURL"]]
                assert (source["chart"], source["targetRevision"]) == (pin["chart"], pin["version"])
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", pin["digest"]), name
            else:  # an OCI chart: by digest, never a tag
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", source["targetRevision"]), name
            for values_file in source.get("helm", {}).get("valueFiles", []):
                assert (ROOT / values_file.removeprefix("$values/")).is_file(), values_file


def test_waves_put_crd_users_after_the_charts_that_install_the_crds() -> None:
    waves = {
        a["metadata"]["name"]: a["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]
        for a in _render()
    }
    assert {name for name, wave in waves.items() if wave == "1"} == WAVE_1
    assert {name for name, wave in waves.items() if wave == "-1"} == WAVE_BEFORE
    assert {name for name, wave in waves.items() if wave == "-2"} == WAVE_FIRST
    assert set(waves.values()) == {"-2", "-1", "0", "1"}


def _chart_values(app: dict[str, Any]) -> dict[str, Any]:
    """A pinned chart child's Helm settings: its first source's, as cluster.sh's precreate_crds
    picks them (`sources`, the chart and this repo's values). None for a chart from this repo,
    a single `source` (deploy/policies, PT-275), and for Headlamp, whose chart is second."""
    sources = app["spec"].get("sources") or [{}]
    helm: dict[str, Any] = sources[0].get("helm", {})
    return helm


def test_a_profile_layers_its_file_of_the_same_name_over_each_chart_s_values() -> None:
    """With a profile (DESIGN, Profiles), each chart child adds
    deploy/profiles/<profile>/<its values file's name> after kind's, and tolerates it
    missing; without one, nothing is added (kind's render is unchanged)."""
    charts = [a for a in _render(*ALL_ON) if _chart_values(a)]
    assert charts
    for app in charts:
        assert len(_chart_values(app)["valueFiles"]) == 1, app["metadata"]["name"]
        assert "ignoreMissingValueFiles" not in _chart_values(app), app["metadata"]["name"]
    for app in [a for a in _render(*ALL_ON, "profile=cloud") if _chart_values(a)]:
        helm = _chart_values(app)
        kind, overlay = helm["valueFiles"]
        assert kind.startswith("$values/deploy/kind/"), app["metadata"]["name"]
        assert overlay == "$values/deploy/profiles/cloud/" + Path(kind).name
        assert helm["ignoreMissingValueFiles"] is True


@pytest.mark.parametrize("backups", [True, False])
def test_the_restore_drill_policy_comes_with_the_namespace_it_generates_into(
    backups: bool,
) -> None:
    """The restore drill's GeneratingPolicy writes into the restore-drill namespace, which
    only the backups bring: without them, Kyverno would fail on every ScheduledBackup."""
    apps = {
        a["metadata"]["name"]: a
        for a in _render(f"components.backups={str(backups).lower()}", "org=acme")
    }
    assert ("restore-drill" in apps) is backups
    source = apps["kyverno-policies"]["spec"]["source"]
    # The policies chart, with the org it admits (PT-275).
    assert source["helm"]["valuesObject"] == {"org": "acme", "restoreDrill": backups}
    assert (ROOT / source["path"] / "restore-drill.yaml").is_file()


@pytest.mark.parametrize("own_bucket", [True, False])
def test_a_cluster_with_its_own_bucket_gets_drills_but_no_seaweedfs_or_keys(
    own_bucket: bool,
) -> None:
    """cluster.bucket (a GKE run's, PT-137): the databases archive to it by workload identity,
    so the backups keep their drills but lose the in-cluster bucket and its S3 keys."""
    sets = ("cluster.bucket.url=gs://b", "cluster.bucket.credentials=workloadIdentity")
    apps = {a["metadata"]["name"]: a for a in _render(*(sets if own_bucket else ()))}
    assert ("backups" in apps) is not own_bucket
    source = apps["restore-drill"]["spec"]["source"]
    excluded = source.get("directory", {}).get("exclude")
    assert excluded == ("drill-backup.yaml" if own_bucket else None)
    assert (ROOT / source["path"] / "drill-backup.yaml").is_file()
    assert "kyverno-policies" in apps
    assert apps["kyverno-policies"]["spec"]["source"]["helm"]["valuesObject"]["restoreDrill"]


# modules/gke's and modules/eks's secret_store.
GCPSM: dict[str, Any] = {
    "gcpsm": {
        "projectID": "p",
        "auth": {
            "workloadIdentity": {
                "clusterLocation": "z",
                "clusterName": "c",
                "clusterProjectID": "p",
            }
        },
    }
}
AWS: dict[str, Any] = {
    "aws": {
        "service": "SecretsManager",
        "region": "us-east-2",
        "role": "arn:aws:iam::123456789012:role/platform-eks-secret-store",
    }
}


def _secret_store(*sets: str) -> dict[str, Any]:
    (app,) = [a for a in _render(*sets) if a["metadata"]["name"] == "secret-store"]
    source: dict[str, Any] = app["spec"]["source"]
    return source


def test_kind_s_stores_and_the_kustomization_are_the_same_files() -> None:
    include = _secret_store()["directory"]["include"]
    kustomization = yaml.safe_load((ROOT / "deploy/secrets/kustomization.yaml").read_text())
    assert include == "{" + ",".join(kustomization["resources"]) + "}"
    assert "kustomize" not in _secret_store()


def _gateway(*sets: str) -> dict[str, Any]:
    (app,) = [a for a in _render(*sets) if a["metadata"]["name"] == "gateway"]
    source: dict[str, Any] = app["spec"]["source"]
    return source


def test_kind_s_gateway_and_the_kustomization_are_the_same_file() -> None:
    include = _gateway()["directory"]["include"]
    kustomization = yaml.safe_load((ROOT / "deploy/kind/gateway/kustomization.yaml").read_text())
    assert [include] == kustomization["resources"]
    assert "kustomize" not in _gateway()


def _front_door_service(tmp_path: Path, *sets: str) -> dict[str, Any]:
    """The EnvoyProxy's Service, as Argo CD builds deploy/kind/gateway with the patch."""
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not installed")
    source = _gateway(*sets)
    (patch,) = source["kustomize"]["patches"]
    (tmp_path / "patch.yaml").write_text(patch["patch"])
    (tmp_path / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "resources": [os.path.relpath(ROOT / "deploy/kind/gateway", tmp_path)],
                "patches": [{"target": patch["target"], "path": "patch.yaml"}],
            }
        )
    )
    built = subprocess.run(
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    (proxy,) = [d for d in yaml.safe_load_all(built) if d and d["kind"] == "EnvoyProxy"]
    service: dict[str, Any] = proxy["spec"]["provider"]["kubernetes"]["envoyService"]
    return service


def test_gateway_service_s_annotations_reach_the_front_door(tmp_path: Path) -> None:
    """cluster.gateway_service (PT-157): the front door's Service takes the type and
    annotations create handed (EKS: the controller's NLB, tagged with the run)."""
    service = _front_door_service(
        tmp_path,
        "cluster.gateway_service.type=LoadBalancer",
        "cluster.gateway_service.annotations.service\\.beta\\.kubernetes\\.io/aws-load-balancer-type=external",
    )
    assert service["type"] == "LoadBalancer"
    assert service["annotations"] == {
        "service.beta.kubernetes.io/aws-load-balancer-type": "external"
    }
    assert "loadBalancerSourceRanges" not in service
    # GKE's hands no annotations: the Service keeps none.
    assert "annotations" not in _front_door_service(
        tmp_path, "cluster.gateway_service.type=LoadBalancer"
    )


def test_with_front_door_sources_only_they_reach_the_load_balancer(tmp_path: Path) -> None:
    """cluster.front_door_sources (PT-149): Argo CD builds deploy/kind/gateway with the
    Application's patch, and the front door's Service admits only those addresses."""
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not installed")
    source = _gateway("cluster.front_door_sources={203.0.113.7/32}")
    assert "directory" not in source
    (patch,) = source["kustomize"]["patches"]
    (tmp_path / "patch.yaml").write_text(patch["patch"])
    (tmp_path / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "resources": [os.path.relpath(ROOT / "deploy/kind/gateway", tmp_path)],
                "patches": [{"target": patch["target"], "path": "patch.yaml"}],
            }
        )
    )
    built = subprocess.run(
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    kind = [
        d for d in yaml.safe_load_all((ROOT / "deploy/kind/gateway/gateway.yaml").read_text()) if d
    ]
    docs = [d for d in yaml.safe_load_all(built) if d]
    assert len(docs) == len(kind)
    (proxy,) = [d for d in docs if d["kind"] == "EnvoyProxy"]
    service = proxy["spec"]["provider"]["kubernetes"]["envoyService"]
    assert service["loadBalancerSourceRanges"] == ["203.0.113.7/32"]
    assert service["type"] == "LoadBalancer"


def test_more_front_door_replicas_add_the_replica_count_and_a_budget_to_the_patch() -> None:
    """frontDoorReplicas above 1 (the cloud profiles, PT-301): the EnvoyProxy gets that many
    proxies and a PodDisruptionBudget, with no front_door_sources or gateway_service; at the
    default of 1 the Application is as it was."""
    source = _gateway("frontDoorReplicas=2")
    assert "directory" not in source
    (patch,) = source["kustomize"]["patches"]
    assert patch["target"]["kind"] == "EnvoyProxy"
    assert yaml.safe_load(patch["patch"]) == [
        {
            "op": "replace",
            "path": "/spec/provider/kubernetes/envoyDeployment/replicas",
            "value": 2,
        },
        {
            "op": "add",
            "path": "/spec/provider/kubernetes/envoyPDB",
            "value": {"minAvailable": 1},
        },
    ]
    assert _gateway("frontDoorReplicas=1")["directory"] == {"include": "gateway.yaml"}
    assert _gateway()["directory"] == {"include": "gateway.yaml"}


def _stores(tmp_path: Path, secret_store: dict[str, Any]) -> dict[str, Any]:
    """The ClusterSecretStores Argo CD builds from deploy/secrets with the Application's patch."""
    if shutil.which("kubectl") is None:
        pytest.skip("kubectl not installed")

    def sets(value: Any, path: str) -> list[str]:
        if isinstance(value, dict):
            return [s for k, v in value.items() for s in sets(v, f"{path}.{k}")]
        return [f"{path}={value}"]

    source = _secret_store(*sets(secret_store, "cluster.secret_store"))
    assert "directory" not in source
    (patch,) = source["kustomize"]["patches"]
    (tmp_path / "patch.yaml").write_text(patch["patch"])
    (tmp_path / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "resources": [os.path.relpath(ROOT / "deploy/secrets", tmp_path)],
                "patches": [{"target": patch["target"], "path": "patch.yaml"}],
            }
        )
    )
    built = subprocess.run(
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {
        d["metadata"]["name"]: d
        for d in yaml.safe_load_all(built)
        if d["kind"] == "ClusterSecretStore"
    }


KIND_STORES = {
    d["metadata"]["name"]: d
    for f in ("store.yaml", "bucket-store.yaml", "app-stores.yaml")
    for d in yaml.safe_load_all((ROOT / "deploy/secrets" / f).read_text())
    if d and d["kind"] == "ClusterSecretStore"
}


def test_on_secret_manager_every_store_keeps_its_reader(tmp_path: Path) -> None:
    """cluster.secret_store (DESIGN, Cluster contract): each ClusterSecretStore reads Secret
    Manager as the service account it used on kind, and keeps its conditions."""
    stores = _stores(tmp_path, GCPSM)
    assert stores.keys() == KIND_STORES.keys()
    for name, store in stores.items():
        reader = KIND_STORES[name]["spec"]["provider"]["kubernetes"]["auth"]["serviceAccount"]
        workload_identity = GCPSM["gcpsm"]["auth"]["workloadIdentity"]
        assert store["spec"]["provider"] == {
            "gcpsm": {
                "projectID": "p",
                "auth": {"workloadIdentity": {**workload_identity, "serviceAccountRef": reader}},
            }
        }, name
        assert store["spec"]["conditions"] == KIND_STORES[name]["spec"]["conditions"], name


def test_on_secrets_manager_every_store_names_its_reader_in_a_session_tag(
    tmp_path: Path,
) -> None:
    """cluster.secret_store on EKS (PT-157): External Secrets' broker role becomes the store
    role tagged with the store's reader, and reads only the secrets tagged with it; each
    store keeps its conditions."""
    stores = _stores(tmp_path, AWS)
    assert stores.keys() == KIND_STORES.keys()
    for name, store in stores.items():
        reader = KIND_STORES[name]["spec"]["provider"]["kubernetes"]["auth"]["serviceAccount"]
        assert store["spec"]["provider"] == {
            "aws": {**AWS["aws"], "sessionTags": [{"key": "secret-store", "value": reader["name"]}]}
        }, name
        assert store["spec"]["conditions"] == KIND_STORES[name]["spec"]["conditions"], name


def test_a_provider_the_template_doesn_t_know_goes_in_whole(tmp_path: Path) -> None:
    """A provider block the template doesn't know (PT-167): put in each store unread."""
    vault = {"vault": {"server": "https://vault.example", "path": "secret"}}
    for name, store in _stores(tmp_path, vault).items():
        assert store["spec"]["provider"] == vault, name


def test_components_can_be_switched_off() -> None:
    names = {a["metadata"]["name"] for a in _render(*ALL_OFF)}
    assert names == {
        "platform-project",
        "priority-classes",
        "external-secrets",
        "secret-store",
        "cert-manager",
        "cloudnative-pg",
        "barman-cloud",
        "envoy-gateway",
        "argo-rollouts",
        "gateway",
        "tool-routes",
        "agent-access",
    }
    routes = next(a for a in _render(*ALL_OFF) if a["metadata"]["name"] == "tool-routes")
    assert routes["spec"]["source"]["directory"]["include"] == "argocd.yaml"


def test_argo_cd_manages_itself_from_what_cluster_sh_bootstraps() -> None:
    """The argocd Application (PT-109) renders the chart cluster.sh installs with Helm: the
    same pin, release name, namespace and values file, so it adopts Helm's objects as they
    are. Off unless cluster.sh asks, and never able to prune its own CRDs."""
    assert "argocd" not in {a["metadata"]["name"] for a in _render()}
    (app,) = [a for a in _render(*ALL_ON) if a["metadata"]["name"] == "argocd"]
    chart = app["spec"]["sources"][0]
    pin = VALUES["charts"]["argocd"]
    assert (chart["repoURL"], chart["targetRevision"]) == (pin["repo"], pin["digest"])
    assert chart["helm"]["releaseName"] == "argocd"
    assert chart["helm"]["valueFiles"] == ["$values/deploy/kind/argocd-values.yaml"]
    assert app["spec"]["destination"]["namespace"] == "argocd"
    assert "managedNamespaceMetadata" not in app["spec"]["syncPolicy"]
    assert not app["spec"]["syncPolicy"]["automated"].get("allowEmpty")
    script = (ROOT / "scripts/cluster.sh").read_text()
    start = script.index("read -r ARGOCD_CHART")
    read_pin = script[start : script.index("\n", script.index("values.yaml", start))]
    echo = 'echo "$ARGOCD_CHART $ARGOCD_VERSION $ARGOCD_DIGEST"'
    read = subprocess.run(
        ["bash", "-c", f"ROOT={ROOT}\n{read_pin}\n{echo}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert read.stdout.split() == [pin["repo"], pin["version"], pin["digest"]]
    # The same layering as the Application's, kind's file then the profile's of the same name
    # when there is one (PT-302).
    assert 'local values=(--values "$ROOT/deploy/kind/argocd-values.yaml")' in script
    assert (
        'if [[ -n "${PROFILE:-}" && -f "$ROOT/deploy/profiles/$PROFILE/argocd-values.yaml" ]]'
        in script
    )
    assert 'values+=(--values "$ROOT/deploy/profiles/$PROFILE/argocd-values.yaml")' in script
    (with_profile,) = [
        a for a in _render(*ALL_ON, "profile=gke") if a["metadata"]["name"] == "argocd"
    ]
    helm = with_profile["spec"]["sources"][0]["helm"]
    assert helm["valueFiles"] == [
        "$values/deploy/kind/argocd-values.yaml",
        "$values/deploy/profiles/gke/argocd-values.yaml",
    ]
    assert helm["ignoreMissingValueFiles"] is True
    assert 'helm upgrade --install argocd "$ARGOCD_CHART@$ARGOCD_DIGEST"' in script
    # A fresh cluster's bootstrap (PT-147): the same chart and values, no Helm release,
    # applied as the field manager the Application syncs with.
    fresh = script[script.index("install_argocd() {") : script.index("helm upgrade --install")]
    assert (
        'helm template argocd "$ARGOCD_CHART@$ARGOCD_DIGEST" --version "$ARGOCD_VERSION"' in fresh
    )
    assert '--namespace argocd "${values[@]}"' in fresh
    upgrade = script[script.index("helm upgrade --install") :]
    assert '--namespace argocd "${values[@]}"' in upgrade[: upgrade.index("\n}")]
    assert 'apply_retry "argocd: install" --server-side --field-manager=argocd-controller' in fresh
    crds = yaml.safe_load((ROOT / "deploy/kind/argocd-values.yaml").read_text())["crds"]
    options = crds["annotations"]["argocd.argoproj.io/sync-options"].split(",")
    assert {"Prune=false", "ServerSideApply=true"} <= set(options)


def test_prometheus_and_alertmanager_starting_up_are_progressing() -> None:
    """PT-169: the operator's start-up reasons read Progressing, not Degraded, so a fresh
    sync doesn't fail and retry; any other reason is still Degraded. One check for both."""
    cm = yaml.safe_load((ROOT / "deploy/kind/argocd-values.yaml").read_text())["configs"]["cm"]
    key = "resource.customizations.health.monitoring.coreos.com_"
    prometheus, alertmanager = cm[key + "Prometheus"], cm[key + "Alertmanager"]
    assert prometheus == alertmanager
    for reason in ("SomePodsNotReady", "StatefulSetNotFound", "NoPodReady"):
        assert f"{reason} = true" in prometheus
    assert 'hs.status = "Degraded"' in prometheus


def test_argocd_bootstrap_tracks_its_objects_as_argocd_would() -> None:
    """PT-160: each object but the CRDs carries the tracking-id Argo CD's first sync would add
    (format read off a live cluster), so that sync writes nothing."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    fresh = script[script.index("install_argocd() {") : script.index("helm upgrade --install")]
    start = fresh.index("python3 -c '\n") + len("python3 -c '\n")
    code = fresh[start : fresh.index("\n' >", start)]
    objects = [
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "argocd-cm"}},
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "argocd-server", "annotations": {"a": "b"}},
        },
        {
            "apiVersion": "apiextensions.k8s.io/v1",
            "kind": "CustomResourceDefinition",
            "metadata": {"name": "applications.argoproj.io"},
        },
    ]
    out = subprocess.run(
        ["python3", "-c", code],
        input="\n".join(json.dumps(o, indent=2) for o in objects),
        capture_output=True,
        text=True,
        check=True,
    )
    items = json.loads(out.stdout)["items"]
    key = "argocd.argoproj.io/tracking-id"
    assert [(o["metadata"].get("annotations") or {}).get(key) for o in items] == [
        "argocd:/ConfigMap:argocd/argocd-cm",
        "argocd:rbac.authorization.k8s.io/ClusterRole:argocd/argocd-server",
        None,
    ]
    assert items[1]["metadata"]["annotations"]["a"] == "b"


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_rollouts_plugin_matches_the_node_architecture(arch: str) -> None:
    """PT-168: the plugin comes from its image, pinned by digest for the node's architecture,
    and the controller reads it from a file: no download from github.com at a pod start."""
    app = next(a for a in _render(f"arch={arch}") if a["metadata"]["name"] == "argo-rollouts")
    controller = app["spec"]["sources"][0]["helm"]["valuesObject"]["controller"]
    (plugin,) = controller["trafficRouterPlugins"]
    (init,) = controller["initContainers"]
    assert plugin["location"].startswith("file:///")
    assert "github.com" not in json.dumps(controller)
    pinned = VALUES["gatewayAPIPlugin"]
    assert init["image"] == f"{pinned['image']}@{pinned['digest'][arch]}"
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", pinned["digest"][arch])
    # The init container writes where the controller reads.
    path = plugin["location"].removeprefix("file://")
    assert init["command"][-1] == path
    (mount,) = controller["volumeMounts"]
    assert path.startswith(mount["mountPath"] + "/")
    assert mount["readOnly"]
    assert init["volumeMounts"] == [{"name": mount["name"], "mountPath": mount["mountPath"]}]


def test_helm_releases_handed_over_are_the_ones_argo_cd_renders() -> None:
    """cluster.sh deletes these Helm records once Argo CD owns the resources: each name must
    be one Argo CD renders (charts added later, like External Secrets, were never Helm's),
    with every component cluster.sh turns on (Argo CD's own included, PT-109)."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    match = re.search(r"^HELM_RELEASES=\(([^)]*)\)", script, re.M)
    assert match
    handed_over = set(match[1].split())
    assert "argocd/argocd" in handed_over
    assert '{"name":"components.argocd","value":"true"}' in script
    rendered = {
        f"{a['spec']['destination']['namespace']}/{a['spec']['sources'][0]['helm']['releaseName']}"
        for a in _render(*ALL_ON)
        if "helm" in a["spec"].get("sources", [{}])[0]  # a chart (backups is git only)
    }
    assert handed_over <= rendered


def test_one_application_sets_each_namespaces_labels() -> None:
    """Two Applications in one namespace (CloudNativePG and its plugin): only one of them may
    manage the namespace's metadata, or each sync would undo the other's."""
    managers: dict[str, list[str]] = {}
    for app in _render(*ALL_ON):
        if "managedNamespaceMetadata" in app["spec"]["syncPolicy"]:
            ns = app["spec"]["destination"]["namespace"]
            managers.setdefault(ns, []).append(app["metadata"]["name"])
    assert {ns: names for ns, names in managers.items() if len(names) > 1} == {}
    assert managers["cnpg-system"] == ["cloudnative-pg"]


def test_logs_ship_with_monitoring_and_leave_its_namespace_labels_alone() -> None:
    """VictoriaLogs lives in kube-prometheus-stack's namespace: installed and skipped with
    it (cluster.sh's MONITORING knob), and the Pod Security label stays the monitoring
    Application's to set."""
    (logs,) = [a for a in _render() if a["metadata"]["name"] == "logs"]
    assert logs["spec"]["destination"]["namespace"] == "monitoring"
    assert "managedNamespaceMetadata" not in logs["spec"]["syncPolicy"]
    chart = logs["spec"]["sources"][0]
    assert chart["repoURL"] == VALUES["charts"]["victoriaLogs"]["repo"]
    assert chart["helm"]["valueFiles"] == ["$values/deploy/kind/victoria-logs-values.yaml"]
    without = {a["metadata"]["name"] for a in _render("components.monitoring=false")}
    assert not {"logs", "monitoring"} & without


def test_slack_is_wired_only_where_the_store_has_the_webhooks() -> None:
    """The webhooks are loaded by hand, so a fresh cluster has none: with their
    ExternalSecret the monitoring Application would wait on it for good and take the root
    with it (links #157's e2e). Without `components.slack` neither the ExternalSecret nor
    Alertmanager's mount of its Secret is there; cluster.sh sets it from the store."""

    def monitoring(*sets: str) -> tuple[str, dict[str, Any]]:
        (app,) = [a for a in _render(*sets) if a["metadata"]["name"] == "monitoring"]
        chart, _, extra = app["spec"]["sources"]
        assert extra["path"] == "deploy/secrets"
        return extra["directory"]["include"], chart["helm"].get("valuesObject", {})

    assert monitoring() == ("{monitoring.yaml,alertmanager-slack.yaml}", {})
    assert monitoring("components.slack=false") == (
        "monitoring.yaml",
        {"alertmanager": {"alertmanagerSpec": {"secrets": []}}},
    )
    # What the switch removes is all there is: the mount in the values file, one
    # ExternalSecret in the file, and the store Secret cluster.sh looks for by that name.
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    assert values["alertmanager"]["alertmanagerSpec"]["secrets"] == ["alertmanager-slack"]
    (es,) = yaml.safe_load_all((ROOT / "deploy/secrets/alertmanager-slack.yaml").read_text())
    assert {ref["remoteRef"]["key"] for ref in es["spec"]["data"]} == {"alertmanager-slack"}
    lib = (ROOT / "scripts/lib/slack.sh").read_text()
    assert "SLACK_STORE_SECRET=alertmanager-slack " in lib
    assert "SLACK_TOKEN_KEY=bot-token " in lib
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert '{"name":"components.slack","value":"%s"}' in script


def _store_lookup(kubectl: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """scripts/lib/slack.sh's store lookup, as cluster.sh calls it (set -e, an assignment),
    with `kubectl` replaced by a script whose body is `kubectl`."""
    stub = tmp_path / "kubectl"
    stub.write_text(f"#!/bin/sh\n{kubectl}\n")
    stub.chmod(0o755)
    lookup = 'found=$(slack_token_in_store kind-x); echo "[$found]"'
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; source scripts/lib/slack.sh; {lookup}"],
        cwd=ROOT,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_slack_token_lookup_tells_found_missing_and_failed_apart(tmp_path: Path) -> None:
    """cluster.sh switches Slack on with "found", fails `up` at the end on "" (PT-97), and
    stops at once when the lookup itself fails: an unreachable API server isn't a missing
    token."""
    found = _store_lookup("printf found", tmp_path)
    assert (found.returncode, found.stdout) == (0, "[found]\n")
    missing = _store_lookup("true", tmp_path)
    assert (missing.returncode, missing.stdout) == (0, "[]\n")
    failed = _store_lookup("exit 1", tmp_path)
    assert failed.returncode != 0
    assert failed.stdout == ""


def test_slack_on_without_its_token_fails_up_after_the_rest() -> None:
    """SLACK=0 leaves Slack out, quietly; Slack on (with monitoring) needs the token, and
    without it `up` brings up everything else, then exits non-zero (PT-97). Apps' CI has no
    token: the reusable kind e2e runs `up` with SLACK=0, on both tries. (`up` is create, then
    install: the platform and its Slack check are install's.)"""
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert "  if on MONITORING && on SLACK; then\n" in script
    install = script[
        script.index("\ninstall() {") : script.index("\n}\n", script.index("\ninstall() {"))
    ]
    last = "  if ((SLACK_MISSING)); then\n    slack_token_missing\n    exit 1\n  fi"
    assert install.endswith(last)
    e2e = (ROOT / ".github/workflows/reusable-kind-e2e.yml").read_text()
    assert e2e.count(".platform/scripts/cluster.sh up") == e2e.count('SLACK: "0"') == 2


def test_the_kind_e2e_preloads_grafanas_images_in_the_background() -> None:
    """PT-169: Grafana's images go into the kind node while the platform comes up, in the
    background (nohup, &), started before the platform's first try; the script reads them from
    the pinned kube-prometheus-stack's Grafana Deployment."""
    e2e = yaml.safe_load((ROOT / ".github/workflows/reusable-kind-e2e.yml").read_text())
    steps = e2e["jobs"]["e2e"]["steps"]
    names = [s.get("name") for s in steps]
    preload = steps[names.index("Grafana's images into kind, in the background")]
    assert names.index("Grafana's images into kind, in the background") < names.index(
        "Platform through Argo CD"
    )
    assert "nohup .platform/scripts/kind-preload-images.sh shortly" in preload["run"]
    assert preload["run"].rstrip().endswith("&")
    script = (ROOT / "scripts/kind-preload-images.sh").read_text()
    assert "--show-only charts/grafana/templates/deployment.yaml" in script
    assert '"$ROOT/deploy/kind/monitoring-values.yaml"' in script


def test_privileged_namespaces_hold_one_application_each() -> None:
    """Reading the node's files takes a hostPath volume, which Pod Security allows only at
    "privileged": the log collector and node-exporter each have a namespace at that level
    that holds nothing else, and the collector's is the one the store's NetworkPolicy lets
    write."""
    privileged = {
        a["spec"]["destination"]["namespace"]
        for a in _render()
        if "privileged"
        in a["spec"]["syncPolicy"].get("managedNamespaceMetadata", {}).get("labels", {}).values()
    }
    assert privileged == {"log-collector", "node-exporter"}
    without_monitoring = {a["metadata"]["name"] for a in _render("components.monitoring=false")}
    for ns in privileged:
        in_it = [a for a in _render() if a["spec"]["destination"]["namespace"] == ns]
        assert [a["metadata"]["name"] for a in in_it] == [ns]
        assert ns not in without_monitoring
    store = yaml.safe_load((ROOT / "deploy/kind/victoria-logs-values.yaml").read_text())
    (rule,) = store["networkPolicy"]["ingress"]
    assert store["networkPolicy"]["enabled"] is True
    assert rule["ports"] == [{"port": 9428, "protocol": "TCP"}]
    assert rule["from"] == [
        {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "log-collector"}}},
        {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "grafana"}}},
        {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}}},
    ]


@pytest.mark.integration
def test_the_log_collector_gets_less_than_its_namespace_allows() -> None:
    """The chart, rendered with our values: no host network, PID or IPC, no privileged
    container or capability, the node's disk read-only except its state directory, and no
    stream field beyond where a line came from (a per-request one would be a stream each)."""
    chart = VALUES["charts"]["logCollector"]
    _render()  # skips without helm
    out = subprocess.run(
        [
            *("helm", "template", "log-collector", f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "log-collector"),
            *("--values", str(ROOT / "deploy/kind/log-collector-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    (daemonset,) = [d for d in docs if d["kind"] == "DaemonSet"]
    pod = daemonset["spec"]["template"]["spec"]
    assert not {"hostNetwork", "hostPID", "hostIPC", "initContainers"} & set(pod)
    (container,) = pod["containers"]
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
    }
    host_paths = {v["name"]: v["hostPath"]["path"] for v in pod["volumes"]}
    assert set(host_paths.values()) == {"/var/log", "/var/lib/vl-collector"}
    assert len(host_paths) == len(pod["volumes"])  # no other kind of volume either
    writable = {m["name"] for m in container["volumeMounts"] if not m.get("readOnly")}
    assert {host_paths[name] for name in writable} == {"/var/lib/vl-collector"}
    args = container["args"]
    assert "--remoteWrite.url=http://victoria-logs.monitoring.svc:9428/insert/native" in args
    assert (
        "--kubernetesCollector.streamFields="
        "kubernetes.container_name,kubernetes.pod_name,kubernetes.pod_namespace"
    ) in args
    # What it may read from the API: where pods run, nothing of theirs.
    (role,) = [d for d in docs if d["kind"] == "ClusterRole"]
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["nodes", "namespaces", "pods"],
            "verbs": ["get", "list", "watch"],
        }
    ]


def test_the_provenance_canary_only_asks_as_a_dry_run() -> None:
    """The provenance canary (PT-30): a CronJob that asks, as a server-side dry-run, for a
    Pod with a real release to be admitted in a namespace of its own. It may create Pods
    there and nothing else, and an admission policy refuses any create that isn't a
    dry-run, so the namespace, which carries the apps' label, stays empty."""
    docs = list(yaml.safe_load_all((ROOT / "deploy/kind/provenance-canary.yaml").read_text()))
    by_kind = {d["kind"]: d for d in docs}
    assert len(by_kind) == len(docs)  # one of each
    assert set(by_kind) == {
        *("ServiceAccount", "Role", "RoleBinding", "ConfigMap", "CronJob"),
        *("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"),
    }
    asks_in = "provenance-canary"
    namespaces = {kind: d["metadata"].get("namespace") for kind, d in by_kind.items()}
    assert namespaces == {
        **dict.fromkeys(("ServiceAccount", "ConfigMap", "CronJob"), "monitoring"),
        **dict.fromkeys(("Role", "RoleBinding"), asks_in),
        **dict.fromkeys(("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")),
    }
    assert by_kind["Role"]["rules"] == [
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["create"]}
    ]
    sa = by_kind["ServiceAccount"]["metadata"]["name"]
    assert by_kind["RoleBinding"]["roleRef"]["name"] == by_kind["Role"]["metadata"]["name"]
    assert by_kind["RoleBinding"]["subjects"] == [
        {"kind": "ServiceAccount", "name": sa, "namespace": "monitoring"}
    ]

    # Dry-runs only, for every Pod create in that namespace and nowhere else.
    policy = by_kind["ValidatingAdmissionPolicy"]["spec"]
    assert policy["failurePolicy"] == "Fail"
    (rule,) = policy["matchConstraints"]["resourceRules"]
    assert (rule["resources"], rule["operations"]) == (["pods"], ["CREATE"])
    assert [v["expression"] for v in policy["validations"]] == [
        "has(request.dryRun) && request.dryRun"
    ]
    binding = by_kind["ValidatingAdmissionPolicyBinding"]["spec"]
    assert binding["policyName"] == by_kind["ValidatingAdmissionPolicy"]["metadata"]["name"]
    assert binding["validationActions"] == ["Deny"]
    assert binding["matchResources"] == {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": asks_in}}
    }

    # What it asks for: the release CI verifies against the real registry, and nothing a
    # "restricted" namespace would refuse for a reason of its own.
    asked = yaml.safe_load(by_kind["ConfigMap"]["data"]["pod.yaml"])
    assert asked["metadata"]["namespace"] == asks_in
    assert [c["image"] for c in asked["spec"]["containers"]] == [test_verify_image.RELEASE]
    assert asked["spec"]["securityContext"]["runAsNonRoot"] is True
    assert asked["spec"]["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}

    # A failed run must not turn the Application, and the root, Degraded in Argo CD.
    assert by_kind["CronJob"]["metadata"]["annotations"] == {
        "argocd.argoproj.io/ignore-healthcheck": "true"
    }
    cron = by_kind["CronJob"]["spec"]
    job = cron["jobTemplate"]["spec"]
    assert cron["concurrencyPolicy"] == "Forbid"
    assert "startingDeadlineSeconds" not in cron  # a run missed asleep starts on waking
    assert job["backoffLimit"] == 0
    # Gone before KubeJobFailed (15 minutes) would speak for a failed run.
    assert job["ttlSecondsAfterFinished"] < 15 * 60
    pod = job["template"]["spec"]
    assert pod["serviceAccountName"] == sa
    assert pod["restartPolicy"] == "Never"
    assert pod["securityContext"]["runAsNonRoot"] is True
    (container,) = pod["containers"]
    assert re.fullmatch(r"registry\.k8s\.io/kubectl@sha256:[0-9a-f]{64}", container["image"])
    # Its kubeconfig, its timeout and the Job's deadline: tests/test_canary_wait.py (PT-357).
    bounds = ("--kubeconfig=", "--request-timeout=")
    asks = [a for a in container["args"] if not a.startswith(bounds)]
    assert asks == ["create", "--dry-run=server", "-f", "/canary/pod.yaml"]
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
    }
    (volume,) = pod["volumes"]
    assert volume["configMap"]["name"] == by_kind["ConfigMap"]["metadata"]["name"]
    # Before the ask, a bounded wait for ghcr.io and Kyverno (PT-212; tests/test_canary_wait.py).
    (wait,) = pod["initContainers"]
    assert "@sha256:" in wait["image"]
    assert wait["securityContext"] == container["securityContext"]

    # Its Application: only with the policies and the monitoring stack; the namespace it
    # asks in is "restricted" and labelled as the app whose image it asks for.
    (app,) = [a for a in _render() if a["metadata"]["name"] == "provenance-canary"]
    assert app["spec"]["destination"]["namespace"] == asks_in
    assert app["spec"]["source"]["directory"] == {"include": "provenance-canary.yaml"}
    assert app["spec"]["syncPolicy"]["managedNamespaceMetadata"]["labels"] == {
        "pod-security.kubernetes.io/enforce": "restricted",
        "easypeasyops.github.io/app": test_verify_image.RELEASE.split("@")[0].split("/")[-1],
    }
    for off in ("components.monitoring=false", "components.policies=false"):
        assert "provenance-canary" not in {a["metadata"]["name"] for a in _render(off)}, off


def test_the_event_exporter_reads_events_and_nothing_else() -> None:
    """Kubernetes events into the logs (PT-24): one pod, in a namespace of its own at
    "restricted", that may list and watch events and nothing else, writes them to its stdout
    for the log collector, and admits no connection."""
    docs = list(yaml.safe_load_all((ROOT / "deploy/kind/event-exporter.yaml").read_text()))
    by_kind = {d["kind"]: d for d in docs}
    assert len(by_kind) == len(docs)  # one of each
    assert set(by_kind) == {
        *("ServiceAccount", "ClusterRole", "ClusterRoleBinding"),
        *("ConfigMap", "Deployment", "NetworkPolicy"),
    }
    assert by_kind["ClusterRole"]["rules"] == [
        {"apiGroups": [""], "resources": ["events"], "verbs": ["list", "watch"]}
    ]
    binding = by_kind["ClusterRoleBinding"]
    assert binding["roleRef"]["name"] == by_kind["ClusterRole"]["metadata"]["name"]
    sa = by_kind["ServiceAccount"]["metadata"]["name"]
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": sa, "namespace": "event-exporter"}
    ]

    deployment = by_kind["Deployment"]["spec"]
    assert deployment["replicas"] == 1  # two would write every event twice
    pod = deployment["template"]["spec"]
    assert pod["serviceAccountName"] == sa
    assert not any(pod.get(k) for k in ("hostNetwork", "hostPID", "hostIPC", "initContainers"))
    assert [v["name"] for v in pod["volumes"] if set(v) != {"name", "configMap"}] == []
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] != 0
    assert pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    (container,) = pod["containers"]
    assert re.fullmatch(r"[a-z0-9./-]+@sha256:[0-9a-f]{64}", container["image"])
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
    }
    assert "ports" not in container
    policy = by_kind["NetworkPolicy"]["spec"]
    assert policy == {"podSelector": {}, "policyTypes": ["Ingress"]}  # no one may connect

    # Only to its stdout, never asking for the object an event is about (the role has no
    # `get`), and with the fields RUNBOOK's queries search by.
    config = yaml.safe_load(by_kind["ConfigMap"]["data"]["config.yaml"])
    assert config["omitLookup"] is True
    assert "leaderElection" not in config  # it would need leases
    (receiver,) = config["receivers"]
    assert set(receiver) == {"name", "stdout"}
    layout = receiver["stdout"]["layout"]
    assert {"message", "reason", "type"} <= set(layout)
    assert {"kind", "namespace", "name"} <= set(layout["involvedObject"])
    runbook = (ROOT / "docs/RUNBOOK.md").read_text()
    for field in ("involvedObject.kind", "involvedObject.name", "reason", "type"):
        assert f"{field}:=" in runbook, field

    # Its Application: with the logs it writes for, into that namespace alone, "restricted".
    (app,) = [a for a in _render() if a["metadata"]["name"] == "event-exporter"]
    assert app["spec"]["destination"]["namespace"] == "event-exporter"
    assert app["spec"]["source"]["directory"] == {"include": "event-exporter.yaml"}
    assert app["spec"]["syncPolicy"]["managedNamespaceMetadata"]["labels"] == {
        "pod-security.kubernetes.io/enforce": "restricted"
    }
    in_it = [a for a in _render() if a["spec"]["destination"]["namespace"] == "event-exporter"]
    assert in_it == [app]
    assert "event-exporter" not in {
        a["metadata"]["name"] for a in _render("components.monitoring=false")
    }


def test_headlamp_is_read_only_without_a_login_and_only_on_kind() -> None:
    """Headlamp (PT-408): every visitor acts as its ServiceAccount, so that account is bound
    to the agent's read-only role (no Secrets; tests/test_agent_access.py) and to nothing
    else, with Helm, the Service proxy and plugins off. The cloud profiles don't deploy it."""
    values = yaml.safe_load((ROOT / "deploy/kind/headlamp-values.yaml").read_text())
    config = values["config"]
    assert config["unsafeUseServiceAccountToken"] is True
    for off in ("enableHelm", "enableServiceProxy", "watchPlugins"):
        assert config[off] is False, off
    assert config["staticPlugins"] == {"enabled": False}
    assert values["pluginsManager"] == {"enabled": False}
    # The chart's own binding names cluster-admin: never, and not null (it keeps an old one).
    assert values["clusterRoleBinding"] == {"create": False}
    assert set(values["resources"]) == {"requests", "limits"}
    assert "memory" in values["resources"]["limits"]

    binding, policy = yaml.safe_load_all((ROOT / "deploy/kind/headlamp.yaml").read_text())
    assert binding["kind"] == "ClusterRoleBinding"
    assert binding["roleRef"]["name"] == "agent-read"
    assert binding["subjects"] == [
        {
            "kind": "ServiceAccount",
            "name": values["serviceAccount"]["name"],
            "namespace": "headlamp",
        }
    ]
    assert policy["kind"] == "NetworkPolicy"
    assert policy["spec"]["podSelector"] == {}
    assert policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    (ingress,) = policy["spec"]["ingress"]
    assert ingress["from"] == [
        {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": "envoy-gateway-system"}
            }
        }
    ]
    (egress,) = policy["spec"]["egress"]
    assert egress["ports"] == [{"port": 6443, "protocol": "TCP"}]  # the API server, alone

    # Its Application: the pinned chart with those values, the two files, "restricted".
    (app,) = [a for a in _render() if a["metadata"]["name"] == "headlamp"]
    assert app["spec"]["destination"]["namespace"] == "headlamp"
    # The chart second: cluster.sh's precreate_crds reads a first source with `helm` as an
    # OCI chart, and this one is in an HTTP repository.
    values_ref, chart, files = app["spec"]["sources"]
    assert values_ref["ref"] == "values"
    assert "helm" not in values_ref
    assert chart["helm"]["valueFiles"] == ["$values/deploy/kind/headlamp-values.yaml"]
    assert files["path"] == "deploy/kind"
    assert files["directory"] == {
        "recurse": True,
        "include": "{headlamp.yaml,tools/headlamp.yaml}",
    }
    for name in ("headlamp.yaml", "tools/headlamp.yaml"):
        assert (ROOT / "deploy/kind" / name).is_file()
    assert app["spec"]["syncPolicy"]["managedNamespaceMetadata"]["labels"] == {
        "pod-security.kubernetes.io/enforce": "restricted"
    }
    # Off, neither it nor its probe; and off is what both cloud profiles say.
    off = subprocess.run(
        ["helm", "template", "platform", str(CHART), "--set", "arch=amd64"]
        + [a for s in (*FROM_PLATFORM_YAML, "components.headlamp=false") for a in ("--set", s)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "headlamp" not in off
    for cloud in ("gke", "eks"):
        profile = yaml.safe_load((ROOT / f"deploy/profiles/{cloud}/platform.yaml").read_text())
        assert profile["components"]["headlamp"] is False, cloud


@pytest.mark.integration
def test_node_exporter_gets_less_than_its_namespace_allows() -> None:
    """The chart, rendered with our values: the node's /proc, /sys and / read-only and
    nothing else of the node's (no host network, PID or IPC), not root, no privileged
    container or capability, no token and no role in the API, and a NetworkPolicy that
    admits Prometheus alone. On the pod network, or that policy wouldn't apply to it."""
    chart = VALUES["charts"]["nodeExporter"]
    _render()  # skips without helm
    out = subprocess.run(
        [
            *("helm", "template", "node-exporter", f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "node-exporter"),
            *("--values", str(ROOT / "deploy/kind/node-exporter-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    assert {d["kind"] for d in docs} == {
        "DaemonSet",
        "NetworkPolicy",
        "PodMonitor",
        "ServiceAccount",
    }
    (daemonset,) = [d for d in docs if d["kind"] == "DaemonSet"]
    pod = daemonset["spec"]["template"]["spec"]
    assert not any(pod.get(k) for k in ("hostNetwork", "hostPID", "hostIPC", "initContainers"))
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] != 0
    (container,) = pod["containers"]
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert "hostPort" not in str(container["ports"])
    host_paths = {v["name"]: v["hostPath"]["path"] for v in pod["volumes"]}
    assert set(host_paths.values()) == {"/proc", "/sys", "/"}
    assert len(host_paths) == len(pod["volumes"])  # no other kind of volume either
    assert {m["name"] for m in container["volumeMounts"]} == set(host_paths)
    assert all(m["readOnly"] is True for m in container["volumeMounts"])
    (policy,) = [d["spec"] for d in docs if d["kind"] == "NetworkPolicy"]
    assert (
        policy["podSelector"]["matchLabels"].items()
        <= daemonset["spec"]["template"]["metadata"]["labels"].items()
    )
    assert policy["policyTypes"] == ["Egress", "Ingress"]
    assert "egress" not in policy
    assert policy["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "monitoring"}
                    },
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}},
                }
            ],
            "ports": [{"port": 9100, "protocol": "TCP"}],
        }
    ]
    # The stack's node rules and dashboards select this job.
    (monitor,) = [d for d in docs if d["kind"] == "PodMonitor"]
    job_label = monitor["spec"]["jobLabel"]
    assert daemonset["spec"]["template"]["metadata"]["labels"][job_label] == "node-exporter"
    # Our filesystem arguments, in place of the chart's (not beside them).
    exclude = [a for a in container["args"] if a.startswith("--collector.filesystem.")]
    assert exclude == NODE_EXPORTER["defaultArgs"]


def test_node_exporter_reports_the_nodes_disk_once() -> None:
    """The kind node's disk is /var, and Docker binds /etc/hostname, /etc/hosts and
    /etc/resolv.conf into the node from the same disk: reported, each disk alert fires four
    times (docs/RUNBOOK.md, The node's disk is filling up). Our list replaces the chart's,
    so it keeps the chart's own exclusions (chart 6.0.1) and adds the three files."""
    args = dict(a.split("=", 1) for a in NODE_EXPORTER["defaultArgs"])
    assert set(args) == {
        "--collector.filesystem.mount-points-exclude",
        "--collector.filesystem.fs-types-exclude",
    }
    mounts = re.compile(args["--collector.filesystem.mount-points-exclude"])
    for left_out in (
        *("/etc/hostname", "/etc/hosts", "/etc/resolv.conf"),
        # the chart's own
        *("/dev", "/dev/pts", "/proc", "/sys/fs/cgroup"),
        "/run/containerd/io.containerd.runtime.v2.task/k8s.io/0abc/rootfs",
        "/var/lib/kubelet/pods/0abc/volumes/kubernetes.io~empty-dir/cache",
        "/var/lib/docker/overlay2/0abc/merged",
    ):
        assert mounts.search(left_out), left_out
    for kept in ("/var", "/", "/etc", "/etc/hostsx", "/var/local-path-provisioner"):
        assert not mounts.search(kept), kept
    fs_types = re.compile(args["--collector.filesystem.fs-types-exclude"])
    assert all(fs_types.search(t) for t in ("overlay", "proc", "sysfs", "nsfs"))
    assert not fs_types.search("ext4")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "release", "values"),
    [
        ("kubePrometheusStack", "monitoring", "monitoring-values.yaml"),
        ("victoriaLogs", "logs", "victoria-logs-values.yaml"),
        ("blackboxExporter", "blackbox-exporter", "blackbox-exporter-values.yaml"),
        ("tempo", "tempo", "tempo-values.yaml"),  # the traces namespace, also restricted
        ("otelCollector", "trace-collector", "trace-collector-values.yaml"),
    ],
)
def test_monitoring_pods_meet_the_restricted_level(name: str, release: str, values: str) -> None:
    """The monitoring namespace enforces Pod Security "restricted": a pod below it is refused
    at its next start. Every pod the charts there render with our values meets it,
    their install hooks' Jobs too. (Prometheus's and Alertmanager's pods are made by the
    operator, not rendered: the cluster's e2e sees those.)"""
    (monitoring,) = [a for a in _render() if a["metadata"]["name"] == "monitoring"]
    assert monitoring["spec"]["syncPolicy"]["managedNamespaceMetadata"]["labels"] == {
        "pod-security.kubernetes.io/enforce": "restricted"
    }
    chart = VALUES["charts"][name]
    out = subprocess.run(
        [
            *("helm", "template", release, f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "monitoring"),
            *("--values", str(ROOT / "deploy/kind" / values)),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pods = {
        f"{d['kind']}/{d['metadata']['name']}": d["spec"]
        if d["kind"] == "Pod"
        else d["spec"]["template"]["spec"]
        for d in yaml.safe_load_all(out)
        if d and d["kind"] in {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job"}
    }
    assert pods
    for owner, pod in pods.items():
        assert not any(pod.get(k) for k in ("hostNetwork", "hostPID", "hostIPC")), owner
        assert all("hostPath" not in v for v in pod.get("volumes") or []), owner
        of_pod = pod.get("securityContext") or {}
        for container in pod["containers"] + (pod.get("initContainers") or []):
            where = f"{owner}, container {container['name']}"
            own = container.get("securityContext") or {}
            assert own.get("allowPrivilegeEscalation") is False, where
            assert own.get("capabilities") == {"drop": ["ALL"]}, where
            assert not own.get("privileged"), where
            assert (of_pod | own).get("runAsNonRoot") is True, where
            assert (of_pod | own).get("runAsUser") != 0, where
            assert (of_pod | own).get("seccompProfile") == {"type": "RuntimeDefault"}, where


@pytest.mark.integration
def test_the_stack_ships_node_rules_and_dashboards_but_no_exporter_of_its_own() -> None:
    """node-exporter comes from its own chart, in its own namespace; the stack still ships
    the rules and dashboards that read it, selecting the job that exporter has, and the
    disk alerts have their entry in the runbook."""
    chart = VALUES["charts"]["kubePrometheusStack"]
    _render()  # skips without helm
    out = subprocess.run(
        [
            *("helm", "template", "monitoring", f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "monitoring"),
            *("--values", str(ROOT / "deploy/kind/monitoring-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    assert not [d for d in docs if d["kind"] == "DaemonSet"]
    names = {(d["kind"], d["metadata"]["name"]) for d in docs}
    assert {
        ("PrometheusRule", "kps-node-exporter"),
        ("PrometheusRule", "kps-node-exporter.rules"),
        ("PrometheusRule", "kps-node.rules"),
        ("ConfigMap", "kps-nodes"),
    } <= names
    assert ("ConfigMap", "kps-nodes-darwin") not in names
    (rules,) = [d for d in docs if d["metadata"]["name"] == "kps-node-exporter"]
    alerts = {r["alert"]: r["expr"] for g in rules["spec"]["groups"] for r in g["rules"]}
    runbook = (ROOT / "docs/RUNBOOK.md").read_text()
    for alert in ("NodeFilesystemSpaceFillingUp", "NodeFilesystemAlmostOutOfSpace"):
        assert 'job="node-exporter"' in alerts[alert]
        assert f"`{alert}`" in runbook
    assert "NodeClockNotSynchronising" not in alerts  # never true on the Docker VM


@pytest.mark.integration
def test_the_operator_starts_after_its_crds_and_before_what_it_runs() -> None:
    """The Prometheus operator runs the controller of a CRD only if the CRD was there when
    it started, and never looks again: inside the monitoring Application, its CRDs are in
    an earlier wave than its Deployment. What it runs (Prometheus, Alertmanager) is healthy
    only once it runs, so it can't be in a wave before the operator's."""
    chart = VALUES["charts"]["kubePrometheusStack"]
    _render()  # skips without helm
    out = subprocess.run(
        [
            *("helm", "template", "monitoring", f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "monitoring", "--include-crds"),
            *("--values", str(ROOT / "deploy/kind/monitoring-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    wave = {
        (d["kind"], d["metadata"]["name"]): int(
            (d["metadata"].get("annotations") or {}).get("argocd.argoproj.io/sync-wave", 0)
        )
        # Strings only: a CRD's schema has a "=" key, which safe_load can't read.
        for d in yaml.load_all(out, Loader=yaml.BaseLoader)
        if d
    }
    operator = wave[("Deployment", "kps-operator")]
    crds = [w for (kind, _), w in wave.items() if kind == "CustomResourceDefinition"]
    assert len(crds) == 10
    assert max(crds) < operator
    run = {"Prometheus", "Alertmanager", "ThanosRuler", "PrometheusAgent"}
    assert {k for k, _ in wave if k in run} == {"Prometheus", "Alertmanager"}
    assert all(w >= operator for (kind, _), w in wave.items() if kind in run)
    # Its webhook's certificate comes from cert-manager, Ready before the operator mounts it,
    # not from PreSync Jobs that held back the whole Application (PT-169).
    assert wave[("Certificate", "kps-admission")] < operator
    assert not [name for kind, name in wave if kind == "Job"]


@pytest.mark.integration
def test_no_rule_or_dashboard_reads_an_api_server_series_the_scrape_drops() -> None:
    """The API server's scrape drops the buckets of histograms nothing reads (PT-37). A
    stack bump, or a rule or dashboard of ours, that starts reading one must fail here, not
    as a panel with no data or an alert that can never fire."""
    monitoring = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    drop = monitoring["kubeApiServer"]["serviceMonitor"]["metricRelabelings"][-1]
    assert drop["action"] == "drop"
    assert drop["sourceLabels"] == ["__name__"]
    assert len(drop["regex"].split("|")) == 10
    dropped = re.compile(drop["regex"])
    chart = VALUES["charts"]["kubePrometheusStack"]
    _render()  # skips without helm
    out = subprocess.run(
        [
            *("helm", "template", "monitoring", f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "monitoring"),
            *("--values", str(ROOT / "deploy/kind/monitoring-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    (monitor,) = [
        d for d in docs if (d["kind"], d["metadata"]["name"]) == ("ServiceMonitor", "kps-apiserver")
    ]
    assert drop in monitor["spec"]["endpoints"][0]["metricRelabelings"]
    readers = {
        f"{d['kind']}/{d['metadata']['name']}": yaml.safe_dump(d.get("spec") or d.get("data"))
        for d in docs
        if d["kind"] in {"PrometheusRule", "ConfigMap"}
    }
    assert {
        "PrometheusRule/kps-kube-apiserver-availability.rules",
        "ConfigMap/kps-apiserver",
    } <= set(readers)
    for files in (CHART / "files", ROOT / "charts/service/files"):
        readers |= {str(f.relative_to(ROOT)): f.read_text() for f in files.iterdir()}
    assert {name: m.group() for name, text in readers.items() if (m := dropped.search(text))} == {}


def test_grafana_stops_its_old_pod_before_the_new_one_while_it_mounts_a_claim() -> None:
    """The plugin claim attaches to one node at a time: a rolling update whose new pod lands on
    another node waits for a volume the old pod still holds, for good (PT-391, on EKS)."""
    grafana = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())["grafana"]
    assert any("existingClaim" in v for v in grafana["extraVolumes"])
    # Surge 0, not Recreate: an existing Deployment can't be switched to Recreate by an apply.
    assert grafana["deploymentStrategy"] == {
        "type": "RollingUpdate",
        "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
    }


def test_grafana_reads_the_logs_from_the_store_that_admits_it() -> None:
    """Grafana's data source, the store's Service and the store's NetworkPolicy are three
    values files' worth of names: a rename on one side must fail here, not in Explore."""
    grafana = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())["grafana"]
    store = yaml.safe_load((ROOT / "deploy/kind/victoria-logs-values.yaml").read_text())
    (logs,) = [a for a in _render() if a["metadata"]["name"] == "logs"]
    (rule,) = store["networkPolicy"]["ingress"]
    (port,) = rule["ports"]
    (source,) = [
        d
        for d in grafana["datasources"]["datasources.yaml"]["datasources"]
        if d["uid"] == "victorialogs"
    ]
    service = store["server"]["fullnameOverride"]
    namespace = logs["spec"]["destination"]["namespace"]
    assert source["url"] == f"http://{service}.{namespace}.svc:{port['port']}"
    assert source["access"] == "proxy"  # from Grafana's pod: the policy admits no browser
    # The policy admits Grafana's pods by the subchart's name label, in the store's namespace.
    assert {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "grafana"}}} in rule["from"]
    assert "nameOverride" not in grafana
    (monitoring,) = [a for a in _render() if a["metadata"]["name"] == "monitoring"]
    assert monitoring["spec"]["destination"]["namespace"] == namespace
    # The plugin the data source needs, at a pinned version.
    (plugin,) = grafana["plugins"]
    assert re.fullmatch(rf"{re.escape(source['type'])}@\d+\.\d+\.\d+", plugin)
    # Kept on a claim these values declare, mounted where Grafana installs and loads plugins
    # (the chart's GF_PATHS_PLUGINS): a start with no route to grafana.com still has it.
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    (volume,) = grafana["extraVolumes"]
    assert grafana["extraVolumeMounts"] == [
        {"name": volume["name"], "mountPath": "/var/lib/grafana/plugins", "readOnly": False}
    ]
    (claim,) = [m for m in values["extraManifests"] if m["kind"] == "PersistentVolumeClaim"]
    assert volume["existingClaim"] == claim["metadata"]["name"]


def test_traces_are_off_unless_switched_on() -> None:
    """Off (the laptop), no trace Application and no Tempo data source: the render is the one
    the laptop's memory budget was measured on (PT-174)."""
    names = {a["metadata"]["name"] for a in _render()}
    assert not names & {"traces", "trace-collector"}
    (monitoring,) = [a for a in _render() if a["metadata"]["name"] == "monitoring"]
    assert "grafana" not in (_sources(monitoring)[0]["helm"].get("valuesObject") or {})
    on = {a["metadata"]["name"]: a for a in _render("components.traces=true")}
    assert {"traces", "trace-collector"} <= set(on)
    assert on["traces"]["spec"]["syncPolicy"]["managedNamespaceMetadata"]["labels"] == {
        "pod-security.kubernetes.io/enforce": "restricted"
    }


def test_the_traces_path_names_agree() -> None:
    """Apps -> collector -> Tempo <- Grafana: the Services, ports and NetworkPolicies are four
    files' worth of names, and a rename on one side must fail here, not in a run."""
    tempo = yaml.safe_load((ROOT / "deploy/kind/tempo-values.yaml").read_text())
    collector = yaml.safe_load((ROOT / "deploy/kind/trace-collector-values.yaml").read_text())
    policies = {
        d["metadata"]["name"]: d["spec"]
        for d in yaml.safe_load_all((ROOT / "deploy/kind/traces-network-policies.yaml").read_text())
    }
    on = {a["metadata"]["name"]: a for a in _render("components.traces=true")}
    namespace = on["traces"]["spec"]["destination"]["namespace"]
    assert on["trace-collector"]["spec"]["destination"]["namespace"] == namespace
    assert {
        p["metadata"]["namespace"]
        for p in yaml.safe_load_all((ROOT / "deploy/kind/traces-network-policies.yaml").read_text())
    } == {namespace}
    # The policies come with Tempo's Application.
    assert _sources(on["traces"])[-1]["directory"] == {"include": "traces-network-policies.yaml"}
    tempo_host = f"{tempo['fullnameOverride']}.{namespace}.svc"
    # The collector sends to Tempo's OTLP port, which Tempo's policy opens to the collector.
    config = collector["alternateConfig"]
    (exporter,) = config["service"]["pipelines"]["traces"]["exporters"]
    assert config["exporters"][exporter]["endpoint"] == f"{tempo_host}:4317"
    from_collector, from_grafana = policies["tempo"]["ingress"]
    assert from_collector["from"] == [
        {
            "podSelector": {
                "matchLabels": {"app.kubernetes.io/instance": collector["fullnameOverride"]}
            }
        }
    ]
    assert from_collector["ports"] == [{"port": 4317, "protocol": "TCP"}]
    assert policies["tempo"]["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/instance": tempo["fullnameOverride"]
    }
    # Grafana reads Tempo's API, on the port Tempo's policy opens to Grafana.
    (port,) = from_grafana["ports"]
    grafana = _sources(on["monitoring"])[0]["helm"]["valuesObject"]["grafana"]
    (source,) = grafana["datasources"]["tempo.yaml"]["datasources"]
    assert source["url"] == f"http://{tempo_host}:{port['port']}"
    assert source["access"] == "proxy"  # from Grafana's pod: the policy admits no browser
    # Every app namespace may reach the collector's two OTLP ports, as the chart opens them.
    (rule,) = policies["trace-collector"]["ingress"]
    assert rule["from"] == [
        {
            "namespaceSelector": {
                "matchExpressions": [{"key": "easypeasyops.github.io/app", "operator": "Exists"}]
            }
        }
    ]
    assert {p["port"] for p in rule["ports"]} == {4317, 4318}
    assert {k for k, v in collector["ports"].items() if v["enabled"]} == {"otlp", "otlp-http"}


def test_a_trace_and_its_log_lines_link_both_ways() -> None:
    """Tempo's data source links a span to the lines logged under its trace ID, and
    VictoriaLogs' links a line's trace_id back to Tempo (PT-192): two data sources in two
    files, each naming the other's uid and the same field, so a rename on one side fails
    here instead of leaving a dead link in Explore."""
    on = {a["metadata"]["name"]: a for a in _render("components.traces=true")}
    grafana = _sources(on["monitoring"])[0]["helm"]["valuesObject"]["grafana"]
    (tempo,) = grafana["datasources"]["tempo.yaml"]["datasources"]
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())["grafana"]
    (logs,) = [
        d
        for d in values["datasources"]["datasources.yaml"]["datasources"]
        if d["type"] == "victoriametrics-logs-datasource"
    ]
    field = "trace_id"  # what shortly and python-template log (DESIGN, Traces)
    # Span -> logs: a LogsQL query for the trace's ID, around the span's time. `$$`, since
    # Grafana reads a bare `${...}` in a provisioning file as an environment variable.
    to_logs = tempo["jsonData"]["tracesToLogsV2"]
    assert to_logs["datasourceUid"] == logs["uid"]
    assert to_logs["customQuery"] is True
    assert to_logs["query"] == f'{field}:="$${{__trace.traceId}}"'
    # Line -> trace: the line's trace_id field, opened in Tempo as that trace.
    (derived,) = logs["jsonData"]["derivedFields"]
    assert derived["matcherType"] == "label"
    assert derived["matcherRegex"] == derived["name"] == field
    assert derived["datasourceUid"] == tempo["uid"]
    assert derived["url"] == "$${__value.raw}"
    # Off (the laptop) there is no Tempo data source to open: the link is there, but no line
    # carries a trace_id for it to show on, since the apps send no spans there.
    off = {a["metadata"]["name"]: a for a in _render()}
    assert "grafana" not in (_sources(off["monitoring"])[0]["helm"].get("valuesObject") or {})


def test_the_kind_e2e_and_the_cloud_run_check_the_traces_path() -> None:
    """Both turn the traces path on (cluster.sh's TRACES=1, on every try) and check it once
    their apps are checked: the laptop doesn't run it, so they are where it is proven
    (PT-174)."""
    e2e = (ROOT / ".github/workflows/reusable-kind-e2e.yml").read_text()
    assert e2e.count(".platform/scripts/cluster.sh up") == e2e.count('TRACES: "1"') == 2
    run = yaml.safe_load((ROOT / ".github/workflows/cloud-run.yml").read_text())
    (install,) = [
        s
        for s in run["jobs"]["run"]["steps"]
        if s.get("name") == "Install the platform (profile ${{ inputs.provider }})"
    ]
    assert install["env"]["TRACES"] == "1"
    kind_e2e = (ROOT / "scripts/kind-e2e.sh").read_text()
    assert 'e2e_checks "$ns" "$FRONT_DOOR"\nif ' in kind_e2e
    assert 'traces_check "$ns" "$FRONT_DOOR" "$app"\nelse\n  traces_check\nfi\n' in kind_e2e
    cloud = (ROOT / "scripts/cloud-run.sh").read_text()
    assert 'traces_check shortly-staging "http://$ip" shortly\n' in cloud
    # With an app, its span's trace ID is then looked up in its log lines (PT-192).
    checks = (ROOT / "scripts/lib/e2e-checks.sh").read_text()
    call = 'trace_logs_check "$ns" "$app" "$trace"\n'
    assert f"found in Tempo with $app's span\"\n    {call}" in checks
    assert (ROOT / "apps/shortly/envs/staging.yaml").exists()


def test_the_kind_e2e_gives_the_app_the_collector_the_applicationset_does() -> None:
    """kind's e2e installs the app with helm, not through the ApplicationSet, so it sets
    otel.endpoint itself where traces run (PT-181): the same address."""
    apps = (ROOT / "deploy/argocd/platform/templates/apps.yaml").read_text()
    (endpoint,) = re.findall(r'"otel" \(dict "endpoint" "([^"]+)"\)', apps)
    kind_e2e = (ROOT / "scripts/kind-e2e.sh").read_text()
    assert f'--set "otel.endpoint={endpoint}"' in kind_e2e


def test_logs_are_kept_for_a_time_and_a_size_that_fit_the_volume() -> None:
    """The size cap is what keeps the volume from filling: it must stay under the claim."""
    server = yaml.safe_load((ROOT / "deploy/kind/victoria-logs-values.yaml").read_text())["server"]
    assert server["retentionPeriod"] == "30d"
    units = {"MiB": 2**20, "GiB": 2**30, "Mi": 2**20, "Gi": 2**30}

    def size(value: str) -> int:
        (unit,) = [u for u in units if value.endswith(u) and value[: -len(u)].isdigit()]
        return int(value[: -len(unit)]) * units[unit]

    assert size(server["retentionDiskSpaceUsage"]) < size(server["persistentVolume"]["size"])


def test_prometheus_keeps_the_slo_window_and_a_size_that_fits_the_volume() -> None:
    """The SLO rules look back 30 days, so Prometheus keeps that long (PT-393); the size cap,
    not the age, is what keeps the volume from filling."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    spec = values["prometheus"]["prometheusSpec"]
    assert spec["retention"] == "30d"
    claim = spec["storageSpec"]["volumeClaimTemplate"]["spec"]["resources"]["requests"]["storage"]
    assert (spec["retentionSize"], claim) == ("12GB", "15Gi")  # Prometheus reads GB as GiB


def test_the_project_is_kept_from_git() -> None:
    """The child that syncs the AppProject syncs the very file cluster.sh bootstraps with,
    into the namespace the project lives in."""
    (app,) = [a for a in _render() if a["metadata"]["name"] == "platform-project"]
    source = app["spec"]["source"]
    assert (source["path"], source["directory"]["include"]) == (
        "deploy/argocd",
        "platform-project.yaml",
    )
    project = yaml.safe_load((ROOT / "deploy/argocd/platform-project.yaml").read_text())
    assert app["spec"]["destination"]["namespace"] == project["metadata"]["namespace"]
    assert "deploy/argocd/platform-project.yaml" in (ROOT / "scripts/cluster.sh").read_text()


def _root(*args: str) -> dict[str, Any]:
    """The root Application as platform-bootstrap renders it (deploy/argocd/root/)."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    out = subprocess.run(
        [
            "helm",
            "template",
            "platform-root",
            str(ROOT / "deploy/argocd/root"),
            "--set",
            f"repoURL={REPO}",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    root: dict[str, Any]
    (root,) = [d for d in yaml.safe_load_all(out) if d and d["metadata"]["name"] == "platform"]
    return root


BARMAN_SELECTOR = {
    "app.kubernetes.io/name": "plugin-barman-cloud",
    "app.kubernetes.io/instance": "plugin-barman-cloud",
}


def test_a_cloud_run_keeps_two_barman_cloud_plugin_replicas_apart_and_kind_one() -> None:
    """PT-338: the node drill evicted the plugin's only replica and CloudNativePG's operator
    (whose pre-reconcile hook needs the plugin) couldn't reconcile for 30 s. Both clouds run
    two, on different nodes; kind keeps one."""
    gke = yaml.safe_load((ROOT / "deploy/profiles/gke/barman-cloud-values.yaml").read_text())
    eks = yaml.safe_load((ROOT / "deploy/profiles/eks/barman-cloud-values.yaml").read_text())
    assert gke == eks
    assert gke["replicaCount"] == 2
    assert gke["topologySpreadConstraints"] == [
        {
            "maxSkew": 1,
            "topologyKey": "kubernetes.io/hostname",
            "whenUnsatisfiable": "DoNotSchedule",
            "labelSelector": {"matchLabels": BARMAN_SELECTOR},
        }
    ]
    kind = yaml.safe_load((ROOT / "deploy/kind/barman-cloud-values.yaml").read_text())
    assert kind.get("replicaCount", 1) == 1


def test_a_cloud_run_keeps_two_cloudnative_pg_operators_apart_and_kind_one() -> None:
    """PT-348: the node drill evicted the only operator, and the new primary waited 10 s for its
    label, and so for traffic, until another had started."""
    gke = yaml.safe_load((ROOT / "deploy/profiles/gke/cloudnative-pg-values.yaml").read_text())
    eks = yaml.safe_load((ROOT / "deploy/profiles/eks/cloudnative-pg-values.yaml").read_text())
    assert gke == eks
    assert gke["replicaCount"] == 2
    (spread,) = gke["topologySpreadConstraints"]
    # Counted per version: with the old one's pod counted too, an upgrade put both new pods on
    # one node, and its drain took both (GKE run 52207663173).
    assert spread["matchLabelKeys"] == ["pod-template-hash"]
    assert spread["topologyKey"] == "kubernetes.io/hostname"
    assert spread["whenUnsatisfiable"] == "DoNotSchedule"
    assert spread["labelSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "cloudnative-pg",
        "app.kubernetes.io/instance": "cloudnative-pg",
    }
    kind = yaml.safe_load((ROOT / "deploy/kind/cloudnative-pg-values.yaml").read_text())
    assert kind.get("replicaCount", 1) == 1


@pytest.mark.parametrize(
    ("name", "values"),
    [("barman-cloud", "barman-cloud-values"), ("cloudnative-pg", "cloudnative-pg-values")],
)
def test_the_database_applications_layer_the_profiles_values_over_kinds(
    name: str, values: str
) -> None:
    (app,) = [a for a in _render("profile=gke") if a["metadata"]["name"] == name]
    assert app["spec"]["sources"][0]["helm"]["valueFiles"] == [
        f"$values/deploy/kind/{values}.yaml",
        f"$values/deploy/profiles/gke/{values}.yaml",
    ]


def test_the_bootstrap_syncs_the_root_from_git_and_never_prunes_it() -> None:
    """cluster.sh applies only the bootstrap (PT-188): it renders the root chart from this
    repo, and a root it no longer rendered would take every child with it, so no prune."""
    boot = yaml.safe_load((ROOT / "deploy/argocd/platform-bootstrap.yaml").read_text())
    source = boot["spec"]["source"]
    assert (source["repoURL"], source["path"]) == (REPO, "deploy/argocd/root")
    assert boot["spec"]["project"] == "platform"
    assert boot["spec"]["syncPolicy"]["automated"] == {"prune": False, "selfHeal": True}
    assert "deploy/argocd/platform-bootstrap.yaml" in (ROOT / "scripts/cluster.sh").read_text()


def test_the_root_takes_what_cluster_sh_sets() -> None:
    """The values cluster.sh puts in the bootstrap reach the root as they did when it
    applied the root itself: parameters, revision, a profile's values file, the outputs."""
    params = [{"name": "arch", "value": "arm64"}, {"name": "components.argocd", "value": "true"}]
    root = _root(
        "--set-json",
        f"parameters={json.dumps(params)}",
        "--set",
        "revision=0123abc",
        "--set",
        "profile=gke",
        "--set-json",
        'cluster={"name":"run-1"}',
    )
    helm = root["spec"]["source"]["helm"]
    assert root["spec"]["source"]["targetRevision"] == "0123abc"
    assert helm["parameters"][: len(params)] == params  # then git's org and repoURL
    assert helm["valueFiles"][-1] == "../../profiles/gke/platform.yaml"
    assert helm["valuesObject"] == {"cluster": {"name": "run-1"}}
    plain = _root()["spec"]["source"]["helm"]
    assert "valuesObject" not in plain
    assert plain["valueFiles"] == ["../../../apps/front-door-probes.yaml"]


def test_root_application_points_at_the_chart() -> None:
    root = _root()
    assert root["metadata"]["name"] == "platform"
    assert root["spec"]["project"] == "platform"
    assert root["spec"]["source"]["repoURL"] == REPO
    assert root["spec"]["source"]["path"] == "deploy/argocd/platform"
    assert REPO in PROJECT["sourceRepos"]
    # Its values files resolve, inside the repo, from the chart's path as Argo CD resolves them.
    for values in root["spec"]["source"]["helm"]["valueFiles"]:
        assert (CHART / values).resolve().is_relative_to(ROOT)
        assert (CHART / values).is_file()


def test_argo_cd_alerts_ship_only_with_monitoring() -> None:
    def kinds(*sets: str) -> list[str]:
        args = [a for x in ("arch=amd64", *FROM_PLATFORM_YAML, *sets) for a in ("--set", x)]
        out = subprocess.run(
            ["helm", "template", "platform", str(CHART), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [d["kind"] for d in yaml.safe_load_all(out) if d]

    _render()  # skips without helm
    assert {"ServiceMonitor", "PrometheusRule"} <= set(kinds())
    # Their CRDs arrive in wave 0: Argo CD's dry run must not fail the root's whole sync.
    out = subprocess.run(
        ["helm", "template", "platform", str(CHART), "--set", "arch=amd64", *_from_platform_yaml()],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for doc in (
        d for d in yaml.safe_load_all(out) if d and d["apiVersion"] == "monitoring.coreos.com/v1"
    ):
        options = doc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        assert "SkipDryRunOnMissingResource=true" in options, doc["kind"]
    assert not {"ServiceMonitor", "PrometheusRule"} & set(kinds("components.monitoring=false"))


def test_kyverno_alerts_ship_only_with_kyverno() -> None:
    """They fire when Kyverno isn't scraped: without the policies they would fire for good.
    And in the root's own namespace: Kyverno's doesn't exist when the root is first synced."""

    def monitors(*sets: str) -> list[tuple[str, str]]:
        args = [a for x in ("arch=amd64", *FROM_PLATFORM_YAML, *sets) for a in ("--set", x)]
        out = subprocess.run(
            ["helm", "template", "platform", str(CHART), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [
            (d["kind"], d["metadata"]["namespace"])
            for d in yaml.safe_load_all(out)
            if d and d["kind"] != "Application" and d["metadata"]["name"] == "kyverno"
        ]

    _render()  # skips without helm
    assert sorted(monitors()) == [("PrometheusRule", "argocd"), ("ServiceMonitor", "argocd")]
    assert monitors("components.policies=false") == []
    assert monitors("components.monitoring=false") == []


def test_the_operators_monitor_is_the_platforms_not_the_charts() -> None:
    """The CloudNativePG chart renders its PodMonitor whether or not the CRD exists, and the
    operator is installed on every cluster: with the chart's flag on, a cluster without
    monitoring could never sync it. The platform's own goes with the monitoring switch."""
    values = yaml.safe_load((ROOT / "deploy/kind/cloudnative-pg-values.yaml").read_text())
    assert values["monitoring"]["podMonitorEnabled"] is False
    _render()  # skips without helm
    out = subprocess.run(
        ["helm", "template", "platform", str(CHART), "--set", "arch=amd64", *_from_platform_yaml()],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    (monitor,) = [
        d
        for d in yaml.safe_load_all(out)
        if d and d["kind"] == "PodMonitor" and d["metadata"]["name"] == "cloudnative-pg"
    ]
    assert monitor["metadata"]["namespace"] == "argocd"
    assert monitor["spec"]["namespaceSelector"] == {"matchNames": ["cnpg-system"]}


def test_the_rollouts_controllers_monitor_is_the_platforms_not_the_charts() -> None:
    """Argo Rollouts' chart renders its ServiceMonitor whether or not the CRD exists, and the
    controller is installed on every cluster: the chart gives the metrics Service only, and
    the platform's monitor, which goes with the monitoring switch, scrapes it."""
    values = yaml.safe_load((ROOT / "deploy/kind/argo-rollouts-values.yaml").read_text())
    metrics = values["controller"]["metrics"]
    assert metrics == {"enabled": True, "serviceMonitor": {"enabled": False}}

    def monitors(*sets: str) -> list[dict[str, Any]]:
        args = [a for x in ("arch=amd64", *FROM_PLATFORM_YAML, *sets) for a in ("--set", x)]
        out = subprocess.run(
            ["helm", "template", "platform", str(CHART), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [
            d
            for d in yaml.safe_load_all(out)
            if d and d["kind"] == "ServiceMonitor" and d["metadata"]["name"] == "argo-rollouts"
        ]

    _render()  # skips without helm
    (monitor,) = monitors()
    assert monitor["metadata"]["namespace"] == "argocd"
    assert monitor["spec"]["namespaceSelector"] == {"matchNames": ["argo-rollouts"]}
    assert monitor["spec"]["jobLabel"] == "app.kubernetes.io/name"  # job="argo-rollouts"
    assert monitors("components.monitoring=false") == []


def test_vendored_metrics_server_is_the_pinned_release() -> None:
    folder = ROOT / "deploy/platform/metrics-server"
    want, name = (folder / "SHA256SUMS").read_text().split()
    assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == want


# ------------------------------------------------------------------- real registries
def _index_digest(repo: str, chart: str, version: str) -> str:
    """The digest an HTTP Helm repository's index lists for chart's version (its .tgz)."""
    with urllib.request.urlopen(f"{repo}/index.yaml", timeout=20) as resp:  # noqa: S310
        index = yaml.safe_load(resp)
    (entry,) = [e for e in index["entries"][chart] if e["version"] == version]
    return "sha256:" + str(entry["digest"])


def _registry_digest(repo: str, tag: str) -> str:
    """The digest a registry serves for repo:tag (anonymous pull token, HEAD manifest)."""
    host, path = repo.removeprefix("oci://").split("/", 1)
    token_url = {
        "ghcr.io": f"https://ghcr.io/token?scope=repository:{path}:pull",
        "registry-1.docker.io": "https://auth.docker.io/token?service=registry.docker.io"
        f"&scope=repository:{path}:pull",
        "quay.io": f"https://quay.io/v2/auth?service=quay.io&scope=repository:{path}:pull",
    }[host]
    with urllib.request.urlopen(token_url, timeout=20) as resp:  # noqa: S310 (fixed hosts)
        token = json.load(resp)["token"]
    request = urllib.request.Request(
        f"https://{host}/v2/{path}/manifests/{tag}",
        method="HEAD",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.oci.image.manifest.v1+json",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as resp:  # noqa: S310
        return str(resp.headers["Docker-Content-Digest"])


@pytest.mark.integration
@pytest.mark.parametrize("name", sorted(VALUES["charts"]))
def test_chart_versions_still_resolve_to_their_pinned_digests(name: str) -> None:
    chart = VALUES["charts"][name]
    served = (
        _index_digest(chart["repo"], chart["chart"], chart["version"])
        if chart["repo"].startswith("https://")
        else _registry_digest(chart["repo"], chart["version"])
    )
    assert served == chart["digest"], (
        f"{name} {chart['version']} no longer resolves to the pinned digest: re-pushed tag?"
    )


def test_waits_read_a_fresh_comparison() -> None:
    """cluster.sh's wait_synced asks Argo CD for a refresh before it trusts Synced/Healthy:
    right after a spec change the status is the previous comparison's (links #108, on the
    laptop: "platform ready" before Argo CD had looked at the new commit)."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    start = script.index("wait_synced() {")
    body = script[start : script.index("\n}\n", start)]
    refresh = body.index("argocd.argoproj.io/refresh=normal")
    assert refresh < body.index("while ((SECONDS - t0 < timeout))")


def test_waits_say_what_holds_argo_cd() -> None:
    """PT-169: each progress line of a wait also says which Applications aren't compared yet
    or carry a condition, and the repo server's and controller's work, so a slow first sync
    can be read from CI's log."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    start = script.index("wait_synced() {")
    body = script[start : script.index("\n}\n", start)]
    assert "      argocd_load\n" in body
    assert "argocd-repo-server-metrics:8084/proxy/metrics" in script


@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")
def test_the_root_wait_prints_each_health_change_with_what_holds_it(tmp_path: Path) -> None:
    """PT-169: a child turning Progressing between two 30 s progress lines left no trace of
    why. The root's wait polls every 3 s and prints each Application's health change once,
    with its non-Healthy resources and its conditions' messages."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    start = script.index("wait_synced() {")
    assert '[[ "$app" != platform ]] || health_changes $((SECONDS - t0))' in script[start:]
    start = script.index('HEALTH_SEEN=""\n')
    function = script[start : script.index("\n}\n", start) + 3]

    def app(name: str, health: str, **status: Any) -> dict[str, Any]:
        return {"metadata": {"name": name}, "status": {"health": {"status": health}, **status}}

    grafana: dict[str, Any] = {"kind": "Deployment", "name": "grafana"}
    grafana["health"] = {"status": "Progressing", "message": "Waiting for rollout"}
    monitoring = app("monitoring", "Progressing", resources=[grafana])
    crd: dict[str, Any] = {
        "kind": "CustomResourceDefinition",
        "name": "applicationsets.argoproj.io",
    }
    crd["health"] = {"status": "Progressing"}
    error = {"type": "ComparisonError", "message": "error setting app health"}
    polls = [
        [app("argocd", "Healthy", resources=[{"kind": "ConfigMap", "name": "x"}]), monitoring],
        [app("argocd", "Healthy"), monitoring],
        [app("argocd", "Progressing", resources=[crd], conditions=[error]), monitoring],
    ]
    for i, items in enumerate(polls):
        (tmp_path / f"{i}.json").write_text(json.dumps({"items": items}))
    (tmp_path / "kubectl").write_text('#!/bin/bash\ncat "$POLL"\n')
    (tmp_path / "kubectl").chmod(0o755)
    calls = "".join(f"POLL={tmp_path}/{i}.json health_changes {i * 3}\n" for i in range(3))
    out = subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{function}{calls}"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.splitlines() == [
        "  +0s argocd Healthy",
        "  +0s monitoring Progressing [Progressing Deployment/grafana: Waiting for rollout]",
        "  +6s argocd Progressing"
        " [Progressing CustomResourceDefinition/applicationsets.argoproj.io] (ComparisonError)"
        " -- ComparisonError: error setting app health",
    ]


def test_waits_for_the_children_run_side_by_side() -> None:
    """The platform's children are waited for at once, and any one failing fails `up`."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert 'wait_synced "${app#*/}" 300 &\n    pids+=("$!")' in script
    assert 'wait "$pid" || failed=1' in script


def test_children_skip_the_refresh_only_after_a_fresh_bootstrap() -> None:
    """A requested refresh redoes a child's server-side diff (41 s for the 23 children in CI,
    PT-169). Only children this `up` created skip it: on a cluster that was up, a child the
    root just rewrote still shows its last comparison."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert 'NO_REFRESH=${ARGOCD_BOOTSTRAPPED:+1} wait_synced "${app#*/}"' in script
    assert script.count("NO_REFRESH=") == 1
    start = script.index("wait_synced() {")
    body = script[start : script.index("\n}\n", start)]
    assert '[[ -z "${NO_REFRESH:-}" ]] && kubectl -n argocd annotate' in body


def test_crds_created_ahead_from_what_argo_cd_will_render() -> None:
    """scripts/cluster.sh creates the charts' CRDs before Argo CD's controller first reads
    the cluster (precreate_crds, PT-144), reading each chart child's first source: the release name,
    the chart pinned by digest with its version as the line's comment (the digest alone
    isn't enough for `helm template --version`), and value files from this repository."""
    pins = {(p["repo"], p["digest"]): p["version"] for p in VALUES["charts"].values()}
    args = [
        a
        for s in ("arch=amd64", "revision=0123abc", *FROM_PLATFORM_YAML, *ALL_ON)
        for a in ("--set", s)
    ]
    if shutil.which("helm") is None:
        pytest.skip("helm not installed")
    raw = subprocess.run(
        ["helm", "template", "platform", str(CHART), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    charts = [a for a in _render(*ALL_ON) if _chart_values(a)]
    assert len(charts) >= 10
    for app in charts:
        name, chart = app["metadata"]["name"], _sources(app)[0]
        assert chart["helm"]["releaseName"], name
        assert all(f.startswith("$values/") for f in chart["helm"]["valueFiles"]), name
        version = pins[(chart["repoURL"], chart["targetRevision"])]
        assert f"targetRevision: {chart['targetRevision']} # {version}\n" in raw, name
    script = (ROOT / "scripts/cluster.sh").read_text()
    # Beside Argo CD's install (PT-148), and waited for before the first Application.
    start = script.index("\ninstall() {")
    install = script[start : script.index("\n}\n", start)]
    started, argocd = install.index("    precreate_crds &\n"), install.index("  install_argocd\n")
    waited, first_app = install.index('    wait "$crds"'), install.index("  if apps_in_chart; then")
    assert started < argocd < waited < first_app
    assert "--server-side --field-manager=argocd-controller" in script


@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")
def test_precreate_crds_counts_a_crd_without_conditions_as_not_established() -> None:
    """A CRD just applied has no status yet: kubectl's jsonpath filter failed on it and
    ended `cluster.sh up` (#498's kind e2e), so the check reads the list with jq."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    program = re.search(r"kubectl get crd -o json \\\n\s*\| jq -r '([^']+)'", script)
    assert program, "precreate_crds' Established check"
    crds = {
        "items": [
            {"metadata": {"name": "new.x"}},
            {
                "metadata": {"name": "done.x"},
                "status": {"conditions": [{"type": "Established", "status": "True"}]},
            },
            {
                "metadata": {"name": "not-yet.x"},
                "status": {"conditions": [{"type": "Established", "status": "False"}]},
            },
        ]
    }
    out = subprocess.run(
        ["jq", "-r", program[1]], input=json.dumps(crds), capture_output=True, text=True, check=True
    ).stdout
    assert out.splitlines() == ["new.x=", "done.x=True", "not-yet.x=False"]


def _apply_retry(
    tmp_path: Path, errors: list[str], label: str, args: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Runs cluster.sh's apply_retry with a kubectl that fails with each of `errors` in turn,
    then succeeds, and a sleep that doesn't wait. Each kubectl call is logged to `calls`, and
    the stdin of one ending in `-f -` is appended to `stdin_seen`."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    start = script.index("\napply_retry() {")
    function = script[start : script.index("\n}\n", start) + 3]
    for n, error in enumerate(errors, 1):
        (tmp_path / f"error{n}").write_text(error)
    stub = tmp_path / "kubectl"
    stub.write_text(
        f'#!/bin/sh\necho "$*" >>{tmp_path}/calls\n'
        f'case "$*" in *"-f -") cat >>{tmp_path}/stdin_seen;; esac\n'
        f'n=$(wc -l <{tmp_path}/calls | tr -d " ")\n'
        f"[ -f {tmp_path}/error$n ] && {{ cat {tmp_path}/error$n >&2; exit 1; }}\nexit 0\n"
    )
    stub.chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f"{function}sleep() {{ :; }}\napply_retry {shlex.quote(label)} {args}"],
        capture_output=True,
        text=True,
        input=stdin,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
    )


def _apply_crd_batch(tmp_path: Path, errors: list[str]) -> subprocess.CompletedProcess[str]:
    args = f"--server-side --field-manager=argocd-controller -f {tmp_path}/batch6.json"
    return _apply_retry(tmp_path, errors, "crds: batch6.json", args)


def _apply_argocd_install(tmp_path: Path, errors: list[str]) -> subprocess.CompletedProcess[str]:
    args = f"--server-side --field-manager=argocd-controller -n argocd -f {tmp_path}/m.json"
    return _apply_retry(tmp_path, errors, "argocd: install", args)


OPENAPI_TIMEOUT = (
    'error: error validating "/tmp/x/batch6.json": error validating data: Get '
    '"https://abc.gr7.us-east-2.eks.amazonaws.com/openapi/v2?timeout=32s": net/http: '
    "request canceled (Client.Timeout exceeded while awaiting headers)"
)


def test_a_crd_batch_tries_again_when_the_api_server_did_not_answer(tmp_path: Path) -> None:
    """A new EKS control plane's /openapi/v2 timed out under kubectl's validation twice
    (runs 48477485409, 48900122890), failing the install with the server fine (PT-236):
    the batch is tried again and the install goes on, the retry in its log."""
    run = _apply_crd_batch(tmp_path, [OPENAPI_TIMEOUT])
    assert run.returncode == 0, run.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    apply = f"apply --server-side --field-manager=argocd-controller -f {tmp_path}/batch6.json"
    assert calls == [apply, apply]
    assert "crds: batch6.json try 1: the API server didn't answer, again in 5 s" in run.stderr


def test_a_crd_batch_gives_up_after_three_more_tries(tmp_path: Path) -> None:
    run = _apply_crd_batch(tmp_path, [OPENAPI_TIMEOUT] * 4)
    assert run.returncode == 1
    assert len((tmp_path / "calls").read_text().splitlines()) == 4
    assert run.stderr.rstrip().endswith("Client.Timeout exceeded while awaiting headers)")


def test_a_crd_batch_fails_at_once_on_any_other_error(tmp_path: Path) -> None:
    invalid = 'CustomResourceDefinition "x.example.com" is invalid: spec.versions: Required value'
    run = _apply_crd_batch(tmp_path, [invalid])
    assert run.returncode == 1
    assert len((tmp_path / "calls").read_text().splitlines()) == 1
    assert "try 1" not in run.stderr
    assert invalid in run.stderr


BOOTSTRAP_TIMEOUT = (
    'error: error validating "/tmp/tmp.pPefsj8eoA.json": error validating data: unexpected '
    "error when reading response body. Please retry. Original error: net/http: request "
    "canceled (Client.Timeout or context cancellation while reading body)"
)


def test_argocds_install_apply_tries_again_when_the_api_server_did_not_answer(
    tmp_path: Path,
) -> None:
    """EKS run 49922792110: the bootstrap apply's validation read timed out, with no
    openapi/v2 in the error, and ended the install with the server fine (PT-315)."""
    run = _apply_argocd_install(tmp_path, [BOOTSTRAP_TIMEOUT])
    assert run.returncode == 0, run.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    apply = f"apply --server-side --field-manager=argocd-controller -n argocd -f {tmp_path}/m.json"
    assert calls == [apply, apply]
    assert "argocd: install try 1: the API server didn't answer, again in 5 s" in run.stderr


def test_argocds_install_apply_gives_up_after_three_more_tries(tmp_path: Path) -> None:
    run = _apply_argocd_install(tmp_path, [BOOTSTRAP_TIMEOUT] * 4)
    assert run.returncode == 1
    assert len((tmp_path / "calls").read_text().splitlines()) == 4


def test_apply_retry_gives_each_try_the_same_stdin(tmp_path: Path) -> None:
    run = _apply_retry(tmp_path, [BOOTSTRAP_TIMEOUT], "stdin", "--server-side -f -", "kind: X\n")
    assert run.returncode == 0, run.stderr
    assert (tmp_path / "stdin_seen").read_text() == "kind: X\nkind: X\n"


def test_install_argocd_applies_its_bootstrap_through_apply_retry() -> None:
    script = (ROOT / "scripts/cluster.sh").read_text()
    start = script.index("\ninstall_argocd() {")
    function = script[start : script.index("\n}\n", start)]
    assert 'apply_retry "argocd: install"' in function
    assert "kubectl " + "apply --server-side" not in function


@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq")
def test_refresh_argocd_api_list_counts_crds_not_yet_established() -> None:
    """refresh_argocd_api_list checks every CRD from one list, not `kubectl wait crd --all`
    (one read per CRD, about 2 minutes on GKE: PT-147). A CRD without conditions counts."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert "kubectl wait crd" not in script
    program = re.search(r"pending=\$\(jq '([^']+)' <<<\"\$crds\"\)", script)
    assert program, "refresh_argocd_api_list's Established check"
    established = {"conditions": [{"type": "Established", "status": "True"}]}
    not_yet = {"conditions": [{"type": "Established", "status": "False"}]}
    crds = {"items": [{"metadata": {}}, {"status": established}, {"status": not_yet}]}
    out = subprocess.run(
        ["jq", program[1]], input=json.dumps(crds), capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "2"
