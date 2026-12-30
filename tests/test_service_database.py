"""The service chart's database (database.cluster, templates/database.yaml, platform plan 4.2)
agrees with the platform it runs on. The chart's defaults name things the platform provides
in other files; a change on either side alone would render fine and fail in the cluster:
  - its Postgres image is one the admission policy admits in the app namespaces;
  - its bucket keys come from a ClusterSecretStore that exists and may hand out that Secret.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CLUSTER = yaml.safe_load((ROOT / "charts/service/values.yaml").read_text())["database"]["cluster"]


def _docs(path: str) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def _allowed_images() -> list[str]:
    (policy,) = _docs("deploy/policies/allowed-images.yaml")
    (allowed,) = [v for v in policy["spec"]["variables"] if v["name"] == "allowed"]
    # A CEL list of single-quoted regexes, backslashes doubled.
    return [r.replace("\\\\", "\\") for r in re.findall(r"'([^']+)'", allowed["expression"])]


def test_the_default_postgres_image_is_admitted() -> None:
    image = CLUSTER["imageName"]
    assert re.fullmatch(r".+@sha256:[0-9a-f]{64}", image), "pin the default by digest"
    assert any(re.search(r, image) for r in _allowed_images()), image


def test_the_backup_keys_come_from_a_store_that_hands_them_out() -> None:
    backup = CLUSTER["backup"]
    docs = _docs("deploy/secrets/bucket-store.yaml")
    stores = {d["metadata"]["name"] for d in docs if d["kind"] == "ClusterSecretStore"}
    assert backup["secretStore"] in stores
    (role,) = [d for d in docs if d["kind"] == "Role"]
    assert role["rules"][0]["resourceNames"] == [backup["remoteSecret"]]


def _golden(app: str, env: str) -> list[dict[str, Any]]:
    return _docs(f"charts/service/tests/{app}/{env}.golden.yaml")


def _wave(doc: dict[str, Any]) -> int:
    annotations = doc["metadata"].get("annotations") or {}
    return int(annotations.get("argocd.argoproj.io/sync-wave", "0"))


def test_with_its_own_database_the_migration_runs_after_it_and_before_the_app() -> None:
    """The database is created by the same sync, so the migration can't be a PreSync hook
    (it would wait for a database that doesn't exist yet): Argo CD syncs the database,
    holds the wave until the Cluster is healthy, migrates, then rolls out the app."""
    docs = _golden("notes", "staging")
    (job,) = [d for d in docs if d["kind"] == "Job"]
    annotations = job["metadata"]["annotations"]
    assert annotations["argocd.argoproj.io/hook"] == "Sync"  # overrides the Helm hook
    assert annotations["helm.sh/hook"] == "post-install,pre-upgrade"  # plain Helm
    database = [d for d in docs if d["kind"] in ("Cluster", "ObjectStore", "ExternalSecret")]
    app = [d for d in docs if d["kind"] in ("Deployment", "Rollout")]
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    assert max(map(_wave, database + policies)) < _wave(job) < min(map(_wave, app))


def test_without_one_the_migration_is_still_a_pre_install_hook() -> None:
    (job,) = [d for d in _golden("shortly", "prod") if d["kind"] == "Job"]
    annotations = job["metadata"]["annotations"]
    assert "argocd.argoproj.io/hook" not in annotations
    assert annotations["helm.sh/hook"] == "pre-install,pre-upgrade"


def test_with_monitoring_prometheus_scrapes_the_database() -> None:
    """The PodMonitor picks the Cluster's instances, and the database's NetworkPolicy lets
    the app's scraper (and nothing else new) reach their exporter."""
    docs = _golden("notes", "staging")
    (monitor,) = [d for d in docs if d["kind"] == "PodMonitor"]
    assert monitor["spec"]["selector"]["matchLabels"] == {
        "cnpg.io/cluster": "notes-db",
        "cnpg.io/podRole": "instance",
    }
    assert [e["port"] for e in monitor["spec"]["podMetricsEndpoints"]] == ["metrics"]
    (policy,) = [
        d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "notes-db"
    ]
    (exporter,) = [
        r for r in policy["spec"]["ingress"] if r["ports"] == [{"port": 9187, "protocol": "TCP"}]
    ]
    values = yaml.safe_load((ROOT / "charts/service/values.yaml").read_text())
    assert exporter["from"] == values["networkPolicy"]["metricsFrom"]


def test_an_app_at_no_pods_gets_no_service_monitor_but_its_database_is_scraped() -> None:
    """dbcanary's shape: a ServiceMonitor would have no targets, which servicemonitor shows
    as Down; the database's PodMonitor stays."""
    kinds = [d["kind"] for d in _golden("no-pods", "ops")]
    assert "ServiceMonitor" not in kinds
    assert "PodMonitor" in kinds
    assert "ServiceMonitor" in [d["kind"] for d in _golden("notes", "staging")]


def test_with_workload_identity_the_backups_carry_no_keys() -> None:
    """credentials: workloadIdentity (the GKE run, PT-119): the ObjectStore uses GKE's
    credentials for a gs:// path, and nothing copies keys in; keys stays the default."""
    assert CLUSTER["backup"]["credentials"] == "keys"
    docs = _golden("backup-workload-identity", "staging")
    (store,) = [d for d in docs if d["kind"] == "ObjectStore"]
    config = store["spec"]["configuration"]
    assert config["destinationPath"].startswith("gs://")
    assert config["googleCredentials"] == {"gkeEnvironment": True}
    assert "s3Credentials" not in config
    assert "endpointURL" not in config
    assert not [d for d in docs if d["kind"] == "ExternalSecret"]
    (keys,) = [d for d in _golden("notes", "staging") if d["kind"] == "ObjectStore"]
    assert "s3Credentials" in keys["spec"]["configuration"]


@pytest.mark.parametrize(("args", "cpu"), [([], "100m"), (["500m"], "500m")])
def test_the_backup_sidecars_cpu_is_a_value(args: list[str], cpu: str) -> None:
    """PT-348: a cloud profile raises it for one environment (the platform's appValues)."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    app = ROOT / "charts/service/tests/backup-workload-identity"
    out = subprocess.run(
        ["helm", "template", "notes", str(ROOT / "charts/service"), "--set", "image.tag=ci"]
        + ["--values", str(app / "values.yaml"), "--values", str(app / "staging-values.yaml")]
        + [a for v in args for a in ("--set", f"database.cluster.backup.sidecarCpu={v}")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    (store,) = [d for d in yaml.safe_load_all(out) if d and d["kind"] == "ObjectStore"]
    sidecar = store["spec"]["instanceSidecarConfiguration"]
    assert sidecar == {"resources": {"requests": {"cpu": cpu}}}


def test_with_an_iam_role_the_backups_carry_no_keys() -> None:
    """credentials: inheritFromIAMRole (the EKS run, PT-157): the ObjectStore inherits the
    role the pods' service account is given (Pod Identity) for an s3:// path, no keys."""
    docs = _golden("backup-iam-role", "staging")
    (store,) = [d for d in docs if d["kind"] == "ObjectStore"]
    config = store["spec"]["configuration"]
    assert config["destinationPath"].startswith("s3://")
    assert config["s3Credentials"] == {"inheritFromIAMRole": True}
    assert "googleCredentials" not in config
    assert "endpointURL" not in config
    assert not [d for d in docs if d["kind"] == "ExternalSecret"]


DATABASE_FIXTURES = [  # (app, env): every chart fixture with database.cluster on
    ("notes", "staging"),  # backup keys (an ExternalSecret), monitoring
    ("backup-iam-role", "staging"),
    ("backup-workload-identity", "staging"),
    ("no-pods", "ops"),
    ("suspended", "on"),
    ("suspended", "off"),  # suspended
]


def _render_database(app: str, env: str, *extra: str) -> list[dict[str, Any]]:
    """What templates/database.yaml renders for a fixture, layered as chart-golden.sh does."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    values = subprocess.run(
        [str(ROOT / "scripts/chart-golden.sh"), "--values-args", app, env],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    result = subprocess.run(
        [
            "helm",
            "template",
            app,
            str(ROOT / "charts/service"),
            "--namespace",
            f"{app}-{env}",
            *values,
            "--set",
            "image.digest=sha256:" + "0" * 64,
            "--api-versions",
            "monitoring.coreos.com/v1/PodMonitor",
            "--show-only",
            "templates/database.yaml",
            *extra,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


@pytest.mark.parametrize(("app", "env"), DATABASE_FIXTURES)
def test_everything_the_database_template_renders_outlives_the_database_s_values(
    app: str, env: str
) -> None:
    """PT-326: turning database.cluster off, or deleting the Application, keeps the Cluster
    (its data). What keeps it archiving and reachable must stay with it: without the
    ObjectStore and the keys' ExternalSecret the kept database is no longer backed up, and
    without its NetworkPolicy the namespace's default-deny leaves it unreachable. The
    ScheduledBackup alone is pruned with the database's values (option 1): it carries
    Delete=false only, so it survives a deleted Application."""
    docs = _render_database(app, env)
    assert docs
    for doc in docs:
        annotations = doc["metadata"].get("annotations") or {}
        options = set(annotations.get("argocd.argoproj.io/sync-options", "").split(","))
        what = f"{doc['kind']} {doc['metadata']['name']}"
        if doc["kind"] == "ScheduledBackup":
            assert options == {"Delete=false"}, what
        else:
            assert {"Prune=false", "Delete=false"} <= options, what


@pytest.mark.parametrize(("instances", "method"), [(1, None), (2, "switchover")])
def test_a_database_with_a_replica_updates_its_primary_by_switchover(
    instances: int, method: str | None
) -> None:
    """PT-413: CloudNativePG's default, `restart`, restarts the primary in place (staging's
    /readyz unanswered for 42 to 45 s, GKE runs 52408926013 and 52505450825). With a replica
    the chart switches over to it; alone there is none, so the key is left out."""
    docs = _render_database("notes", "staging", "--set", f"database.cluster.instances={instances}")
    (cluster,) = [d for d in docs if d["kind"] == "Cluster"]
    assert cluster["spec"]["instances"] == instances
    assert cluster["spec"].get("primaryUpdateMethod") == method


def test_a_suspended_database_has_no_scheduled_backup() -> None:
    """The suspend path is unchanged: a hibernated Cluster gets no ScheduledBackup, and Argo CD
    prunes the one it had, since it carries no Prune=false."""
    kinds = [d["kind"] for d in _render_database("suspended", "off")]
    assert "Cluster" in kinds
    assert "ScheduledBackup" not in kinds
    assert "ScheduledBackup" in [d["kind"] for d in _render_database("suspended", "on")]
