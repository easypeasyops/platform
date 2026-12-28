"""Profiles (deploy/profiles/<name>/, DESIGN: Profiles): a cluster's values over kind's.

Argo CD ignores a profile's missing file (ignoreMissingValueFiles), so a misnamed one would
be ignored silently: every file must be one a chart child layers, and platform.yaml may set
only values the platform chart has. Each claim in the gke profile gets the cluster's default
StorageClass (cluster contract, default StorageClass): unnamed, or named where a null can't
remove kind's.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_platform import ALL_ON, FROM_PLATFORM_YAML, _render, _sources

ROOT = Path(__file__).resolve().parent.parent
PROFILES = sorted(p for p in (ROOT / "deploy/profiles").iterdir() if p.is_dir())
CHART_VALUES = yaml.safe_load((ROOT / "deploy/argocd/platform/values.yaml").read_text())


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text())


def _merge(base: Any, over: Any) -> Any:
    """Helm's layering of two values files: maps merge, a null deletes, the rest replaces."""
    if not (isinstance(base, dict) and isinstance(over, dict)):
        return over
    merged = dict(base)
    for key, value in over.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = _merge(base.get(key), value)
    return merged


def _keys(values: dict[str, Any], prefix: str = "") -> set[str]:
    out = set()
    for key, value in values.items():
        out.add(prefix + key)
        # appValues' entries are another chart's (the service chart's) values, not platform
        # chart keys: the key itself is checked, not what is under it.
        if isinstance(value, dict) and key != "appValues":
            out |= _keys(value, f"{prefix}{key}.")
    return out


@pytest.mark.parametrize("profile", PROFILES, ids=lambda p: p.name)
def test_every_file_is_one_a_chart_layers(profile: Path) -> None:
    overlays = {
        Path(f).name
        for app in _render(*ALL_ON, f"profile={profile.name}")
        for f in _sources(app)[0].get("helm", {}).get("valueFiles", [])[1:]
    }
    files = {f.name for f in profile.iterdir()} - {"platform.yaml"}
    assert files <= overlays, files - overlays


@pytest.mark.parametrize("profile", PROFILES, ids=lambda p: p.name)
def test_platform_yaml_sets_only_values_the_chart_has(profile: Path) -> None:
    own = _load(profile / "platform.yaml")
    assert _keys(own) <= _keys(CHART_VALUES), _keys(own) - _keys(CHART_VALUES)


def _app_values(app_env: str, *sets: str) -> dict[str, Any]:
    """The platform chart rendered with the gke profile's platform.yaml (and `sets` over it),
    as `cluster.sh` renders the root: the valuesObject line the apps ApplicationSet's template
    patch has in its shortly-staging branch."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    base = ("arch=amd64", "revision=0123abc", *FROM_PLATFORM_YAML, "components.apps=true")
    args = [arg for s in (*base, *sets) for arg in ("--set", s)]
    out = subprocess.run(
        [
            "helm",
            "template",
            "platform",
            str(ROOT / "deploy/argocd/platform"),
            "--values",
            str(ROOT / "deploy/profiles/gke/platform.yaml"),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    (appset,) = [d for d in yaml.safe_load_all(out) if d and d["kind"] == "ApplicationSet"]
    lines = appset["spec"]["templatePatch"].splitlines()
    branch = next(i for i, ln in enumerate(lines) if f'"{app_env}"' in ln)
    line = lines[branch + 1].strip()
    assert line.startswith("valuesObject: "), line
    values: dict[str, Any] = json.loads(line.removeprefix("valuesObject: "))
    return values


def _shortly_staging_values(*sets: str) -> dict[str, Any]:
    return _app_values("shortly-staging", *sets)


def test_the_gke_profile_runs_shortly_staging_with_two_replicas() -> None:
    """The node drill's setup (PT-301): the profile's appValues. A guard: it holds today."""
    values = _shortly_staging_values()
    assert values["replicaCount"] == 2
    assert values["database"]["cluster"]["instances"] == 2


def test_the_gke_profile_gives_shortly_staging_s_backup_sidecar_half_a_cpu() -> None:
    """PT-348: at the chart's 100m the sidecar's lookups took most of a GKE failover."""
    cluster = _shortly_staging_values()["database"]["cluster"]
    assert cluster["backup"]["sidecarCpu"] == "500m"


def test_the_gke_profile_reserves_less_cpu_for_shortly_prod() -> None:
    """PT-348: at prod's own 500m a pod, the drained node's database pod didn't fit on the
    other (GKE run 52207663173), and the sync waited for it."""
    values = _app_values("shortly-prod")
    assert values["resources"] == {"requests": {"cpu": "100m"}}
    assert "replicaCount" not in values


def test_a_set_replica_count_wins_over_the_profile_s_and_keeps_its_database() -> None:
    """PT-316: `--set appValues.shortly-staging.replicaCount=1` (what cluster.sh's root_params
    passes for STAGING_REPLICAS=1) merges over the profile's map: replicaCount is the integer
    1, the database's two instances stay. Helm's own behaviour, so this may pass before the
    change: it is the guard of the mechanism the change relies on."""
    values = _shortly_staging_values("appValues.shortly-staging.replicaCount=1")
    assert values["replicaCount"] == 1
    assert isinstance(values["replicaCount"], int)
    assert values["database"]["cluster"]["instances"] == 2


def _storage_classes(values: Any) -> list[str]:
    if isinstance(values, dict):
        found = [values["storageClassName"]] if "storageClassName" in values else []
        return found + [c for v in values.values() for c in _storage_classes(v)]
    if isinstance(values, list):
        return [c for v in values for c in _storage_classes(v)]
    return []


def _nulls(values: Any, path: str = "") -> list[str]:
    if isinstance(values, dict):
        return [n for k, v in values.items() for n in _nulls(v, f"{path}.{k}")]
    if isinstance(values, list):
        return [n for i, v in enumerate(values) for n in _nulls(v, f"{path}[{i}]")]
    return [path] if values is None else []


def test_gke_claims_get_the_default_class_and_nothing_else_changes() -> None:
    gke = ROOT / "deploy/profiles/gke"
    # VictoriaLogs' chart has storageClassName in its own values, so the profile's null
    # removes kind's class there.
    kind = _load(ROOT / "deploy/kind/victoria-logs-values.yaml")
    assert _storage_classes(kind)  # kind names its class
    assert _storage_classes(_merge(kind, _load(gke / "victoria-logs-values.yaml"))) == []
    # kube-prometheus-stack's storageSpec is {}: a null would reach the Prometheus resource,
    # which server-side apply refuses. So no nulls there, and the class is named.
    own = _load(gke / "monitoring-values.yaml")
    assert _nulls(own) == []
    kind = _load(ROOT / "deploy/kind/monitoring-values.yaml")
    assert _storage_classes(kind)
    merged = _merge(kind, own)
    assert _storage_classes(merged["prometheus"]) == ["standard-rwo"]
    kind_manifests = _load(ROOT / "deploy/kind/monitoring-values.yaml")["extraManifests"]
    for manifest in kind_manifests:
        manifest["spec"].pop("storageClassName", None)
    assert _load(gke / "monitoring-values.yaml")["extraManifests"] == kind_manifests
