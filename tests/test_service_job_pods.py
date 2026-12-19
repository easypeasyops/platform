"""The service chart's job pods (PT-327): the migration Job and each CronJob run the same image
as the app, with the same readOnlyRootFilesystem, so they need the same pod settings: the
pull secrets (a private registry), the node selector and tolerations (a tainted or selected
node pool) and the /tmp volume with its mount (a volume without the mount fixes nothing).
Affinity is the app's alone. Each job pod is compared with the app Deployment's pod from the
same render.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "charts/service"
PLACEMENT = ("imagePullSecrets", "nodeSelector", "tolerations")
TMP_MOUNT = {"name": "tmp", "mountPath": "/tmp"}  # noqa: S108 (a path in the pod, not a file here)

BASE: dict[str, Any] = {
    "app": {"name": "a"},
    "image": {"repository": "ghcr.io/easypeasyops/a", "tag": "t"},
    "migrations": {"enabled": True, "command": ["migrate"]},
    "cronJobs": {
        "nightly": {"schedule": "0 0 * * *", "command": ["run"], "activeDeadlineSeconds": 60}
    },
}
PLACED: dict[str, Any] = {
    "imagePullSecrets": [{"name": "regcred"}],
    "nodeSelector": {"pool": "apps"},
    "tolerations": [{"key": "pool", "operator": "Exists", "effect": "NoSchedule"}],
}


def _render(tmp_path: Path, values: dict[str, Any]) -> list[dict[str, Any]]:
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    values_file = tmp_path / "values.yaml"
    values_file.write_text(yaml.safe_dump(values))
    result = subprocess.run(
        ["helm", "template", "a", str(CHART), "-f", str(values_file)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _of_kind(docs: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    (found,) = (doc for doc in docs if doc["kind"] == kind)
    return found


def _pod_specs(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        "Deployment": _of_kind(docs, "Deployment")["spec"]["template"]["spec"],
        "Job": _of_kind(docs, "Job")["spec"]["template"]["spec"],
        "CronJob": _of_kind(docs, "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"],
    }


def _tmp_volume(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [volume for volume in spec.get("volumes", []) if volume["name"] == "tmp"]


@pytest.mark.parametrize("kind", ["Job", "CronJob"])
def test_a_job_pod_carries_the_apps_pull_secrets_placement_and_tmp(
    tmp_path: Path, kind: str
) -> None:
    specs = _pod_specs(_render(tmp_path, {**BASE, **PLACED}))
    app, job = specs["Deployment"], specs[kind]
    for key in PLACEMENT:
        assert app[key], f"the app pod has no {key}: the fixture is wrong"
        assert job.get(key) == app[key], key
    assert _tmp_volume(app), "the app pod has no tmp volume: the fixture is wrong"
    assert _tmp_volume(job) == _tmp_volume(app)
    assert TMP_MOUNT in job["containers"][0].get("volumeMounts", [])


@pytest.mark.parametrize("kind", ["Job", "CronJob"])
def test_a_job_pod_without_placement_values_has_none_but_still_has_tmp(
    tmp_path: Path, kind: str
) -> None:
    specs = _pod_specs(_render(tmp_path, BASE))
    job = specs[kind]
    for key in PLACEMENT:
        assert key not in job, key
    assert _tmp_volume(job) == _tmp_volume(specs["Deployment"]) != []
    assert TMP_MOUNT in job["containers"][0].get("volumeMounts", [])
