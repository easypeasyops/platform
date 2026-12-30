"""Each app's scrape has a sample limit (PT-379): Prometheus refuses a scrape over it, so one
app's runaway series can't fill the Prometheus every app shares. The service chart's
ServiceMonitor sets it, scripts/check-apps.py holds every app under apps/ to it, and the
platform's Prometheus reports each target's limit, which AppScrapeOverSampleLimit reads.
"""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "charts/service"

_spec = importlib.util.spec_from_file_location("check_apps", ROOT / "scripts/check-apps.py")
assert _spec
assert _spec.loader
check_apps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_apps)


def _template(*sets: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    base = ("app.name=a", "image.repository=ghcr.io/easypeasyops/a", "image.tag=t")
    args = [arg for s in (*base, "monitoring.enabled=true", *sets) for arg in ("--set", s)]
    return subprocess.run(
        ["helm", "template", "a", str(CHART), *args,
         "--api-versions", "monitoring.coreos.com/v1/ServiceMonitor"],
        capture_output=True, text=True,
    )  # fmt: skip


def _limit(*sets: str) -> Any:
    result = _template(*sets)
    assert result.returncode == 0, result.stderr
    (monitor,) = [
        d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "ServiceMonitor"
    ]
    return monitor["spec"].get("sampleLimit")


def test_an_app_that_sets_nothing_has_the_default_limit() -> None:
    assert _limit() == 3000


def test_an_app_can_raise_its_limit() -> None:
    """A number of seven digits stays an integer: Helm would print 1000000 as 1e+06."""
    assert _limit("monitoring.sampleLimit=1000000") == 1000000


@pytest.mark.parametrize("value", ["0", "-1", "null", "many"])
def test_an_app_cant_turn_its_limit_off(value: str) -> None:
    """0 is no limit to Prometheus."""
    result = _template(f"monitoring.sampleLimit={value}")
    assert result.returncode != 0
    assert "sampleLimit" in result.stderr


@pytest.mark.parametrize(("spec", "errors"), [({"sampleLimit": 3000}, 0), ({}, 1)])
def test_check_apps_wants_a_limit_on_every_servicemonitor(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any], errors: int
) -> None:
    monkeypatch.setattr(check_apps, "errors", [])
    docs = [
        {"kind": "Service", "metadata": {"name": "a"}, "spec": {}},
        {"kind": "ServiceMonitor", "metadata": {"name": "a"}, "spec": spec},
    ]
    check_apps.check_sample_limit("apps/a/envs/ops.yaml", docs)
    assert len(check_apps.errors) == errors


def test_prometheus_reports_each_targets_limit() -> None:
    """Without scrape_sample_limit the alert has nothing to compare with, and never fires."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    assert values["prometheus"]["prometheusSpec"]["extraScrapeMetrics"] is True
