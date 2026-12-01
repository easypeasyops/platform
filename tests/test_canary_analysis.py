"""scripts/check-canary-analysis.py: which Applications must have canary analysis, and how a
Rollout shows it has. The cluster and GitHub are faked; cluster.sh runs it for real after `up`.
"""

import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check-canary-analysis.py"
_spec = importlib.util.spec_from_file_location("check_canary_analysis", SCRIPT)
assert _spec
assert _spec.loader
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

REPO = "https://github.com/easypeasyops/links.git"


def _app(files: list[str], parameters: list[dict[str, str]] | None = None) -> dict[str, Any]:
    helm: dict[str, Any] = {"valueFiles": [f"$values/{f}" for f in files]}
    if parameters:
        helm["parameters"] = parameters
    return {
        "metadata": {"name": "shortly-prod"},
        "spec": {
            "destination": {"namespace": "shortly-prod"},
            "sources": [
                {"repoURL": "oci://ghcr.io/easypeasyops/charts/service", "helm": helm},
                {"repoURL": REPO, "targetRevision": "main", "ref": "values"},
            ],
        },
    }


FILES: dict[str, dict[str, Any] | None] = {
    "base.yaml": {"canary": {"enabled": True}, "monitoring": {"enabled": True}},
    "no-monitoring.yaml": {"monitoring": {"enabled": False}},
    "off.yaml": {"suspended": True},
    "empty.yaml": None,
}


def _read(repo: str, revision: str, path: str) -> dict[str, Any]:
    assert (repo, revision) == (REPO, "main")
    return FILES[path] or {}


@pytest.mark.parametrize(
    ("files", "parameters", "want"),
    [
        (["base.yaml"], None, True),
        (["base.yaml", "empty.yaml"], None, True),
        (["base.yaml", "no-monitoring.yaml"], None, False),  # a later file wins
        (["no-monitoring.yaml", "base.yaml"], None, True),
        (["base.yaml", "off.yaml"], None, False),
        (["base.yaml"], [{"name": "suspended", "value": "true"}], False),  # enabled: false
        (["empty.yaml"], None, False),  # the chart's defaults: both off
    ],
)
def test_wants_analysis_layers_the_values_files_as_helm_does(
    files: list[str], parameters: list[dict[str, str]] | None, want: bool
) -> None:
    assert check.wants_analysis(_app(files, parameters), _read) is want


def test_an_application_without_values_from_an_app_repo_is_not_an_app() -> None:
    platform_child = {"metadata": {"name": "kyverno"}, "spec": {"source": {"repoURL": "x"}}}
    assert check.wants_analysis(platform_child, _read) is None


def _rollout(steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {"spec": {"strategy": {"canary": {"steps": steps}}}}


def test_a_rollout_with_pauses_only_has_no_analysis() -> None:
    pause: dict[str, Any] = {"pause": {"duration": "60s"}}
    assert not check.has_analysis(_rollout([{"setWeight": 10}, pause, {"setWeight": 50}, pause]))
    analysis: dict[str, Any] = {"analysis": {"templates": [{"templateName": "shortly-canary"}]}}
    assert check.has_analysis(_rollout([{"setWeight": 10}, analysis]))
