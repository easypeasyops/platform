"""The priority classes (PT-380; docs/DESIGN.md, Priority classes)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_cpu_budget import _application, _argocd
from tests.test_platform import ALL_ON, _render
from tests.test_restore_drill import _drill_cronjob

ROOT = Path(__file__).resolve().parent.parent
FILE = "deploy/platform/priority-classes/priority-classes.yaml"
CLASSES = {c["metadata"]["name"]: c for c in yaml.safe_load_all((ROOT / FILE).read_text())}
# The Applications whose pods can run later; everything else the platform runs is `platform`.
BATCH = {
    "backup-copy",
    "bootstrap-check",
    "chaos-drill",
    "provenance-canary",
}
# Helm hooks whose charts have no value for a class (2026-12-30): they stay 0, above staging.
# Argo CD runs the first two, during a sync; the rest only `helm test` or an uninstall would.
NO_SETTING = {
    "envoy-gateway: Job/eg-gateway-helm-certgen.spec.template.spec",
    "kyverno: Job/kyverno-migrate-resources.spec.template.spec",
    "kyverno: Job/kyverno-rm-webhooks.spec.template.spec",
    "kyverno: Job/kyverno-scale-to-zero.spec.template.spec",
    "kyverno: Pod/kyverno-admission-controller-metrics.spec",
    "kyverno: Pod/kyverno-reports-controller-metrics.spec",
    "monitoring: Pod/grafana-test.spec",
}


def test_prod_outranks_a_pod_without_a_class_which_outranks_staging() -> None:
    """0 is a pod without a class: an app's staging, which moves to a new chart first, must not
    outrank its prod until that moves too. Under -10 a cluster autoscaler ignores the pod."""
    value = {name: c["value"] for name, c in CLASSES.items()}
    assert set(value) == {"platform", "prod", "staging", "batch"}
    assert -10 <= value["batch"] < value["staging"] < 0 < value["prod"] < value["platform"]
    assert not any(c.get("globalDefault") for c in CLASSES.values())


def test_the_classes_exist_before_argo_cd_and_are_never_pruned() -> None:
    """The API server refuses a pod whose class doesn't exist, and Argo CD's pods come first."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    install = script[script.index("\ninstall() {") : script.index("\nplatform() {")]
    assert install.index(FILE) < install.index("\n  install_argocd\n")
    (app,) = [a for a in _render() if a["metadata"]["name"] == "priority-classes"]
    assert app["spec"]["source"]["path"] == str(Path(FILE).parent)
    for name, c in CLASSES.items():
        options = c["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        assert options == "Prune=false", name


def _pod_specs(node: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every pod spec inside a document, wherever it nests (a CronJob's is four levels down)."""
    if isinstance(node, dict):
        containers = node.get("containers")
        if isinstance(containers, list) and any("image" in c for c in containers):
            yield path, node
        for key, value in node.items():
            yield from _pod_specs(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _pod_specs(value, f"{path}[{i}]")


def _classes(docs: list[dict[str, Any]]) -> dict[str, str | None]:
    """The priority class of every pod the documents make, operators' included."""
    out: dict[str, str | None] = {}
    for d in docs:
        name, spec = f"{d['kind']}/{d['metadata']['name']}", d.get("spec") or {}
        if d["kind"] == "CustomResourceDefinition":
            continue
        if d["kind"] in {"Prometheus", "Alertmanager", "Cluster"}:
            out[name] = spec.get("priorityClassName")
        elif d["kind"] == "EnvoyProxy":
            deployment = spec["provider"]["kubernetes"]["envoyDeployment"]
            out[name] = (deployment.get("pod") or {}).get("priorityClassName")
        else:
            for path, pod in _pod_specs(d):
                out[name + path] = pod.get("priorityClassName")
    return out


@pytest.mark.integration
def test_every_platform_pod_has_a_class(tmp_path: Path) -> None:
    """Rendered as the budgets' tests render them, every component on. One without a class is 0,
    and prod's pods would evict it: a controller prod needs, or the front door itself."""
    more = [
        *("components.githubLogin=true", "githubLogin.org=o", "githubLogin.adminTeam=t"),
        *("components.backupCopy=true", "components.stagingStatus=true"),
        *("stagingStatus.app=a", "stagingStatus.appId=1", "stagingStatus.installationId=1"),
    ]
    found = _classes(_argocd())
    for app in _render(*ALL_ON, *more):
        found |= {
            f"{app['metadata']['name']}: {pod}": c
            for pod, c in _classes(_application(app, tmp_path)).items()
        }
    assert len(found) > 30, found
    known = {"platform", "batch", "system-cluster-critical"}
    assert {pod for pod, c in found.items() if c not in known} == NO_SETTING
    batch = {pod.split(":")[0] for pod, c in found.items() if c == "batch"}
    assert batch == BATCH, batch


def test_a_restore_drill_and_its_copy_of_a_database_are_batch() -> None:
    """The drills' CronJob, which a policy generates from text the render above can't read into,
    and the scratch Cluster it makes: neither may take prod's place."""
    drill = _drill_cronjob()["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert drill["priorityClassName"] == "batch"
    script = (ROOT / "scripts/restore-db.sh").read_text()
    copy = script[script.index("\nkind: Cluster\n") : script.index("\n  externalClusters:")]
    assert "\n  priorityClassName: batch\n" in copy
