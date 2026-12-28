"""platform-bootstrap from git (PT-352): what deploy/argocd/root/ renders when the bootstrap
manages itself (`selfManaged`), and that a cluster's own values are never git's to change."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "deploy/argocd/root"
BOOTSTRAP = yaml.safe_load((ROOT / "deploy/argocd/platform-bootstrap.yaml").read_text())
URL = BOOTSTRAP["spec"]["source"]["repoURL"]
ORG = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]["org"]

# As scripts/cluster.sh leaves them on a cluster: the parameters in root_params' order.
PARAMETERS = [
    {"name": "arch", "value": "arm64"},
    {"name": "revision", "value": "0123abc"},
    {"name": "components.backups", "value": "false"},
    {"name": "components.argocd", "value": "true"},
    {"name": "org", "value": ORG, "forceString": True},
    {"name": "repoURL", "value": URL, "forceString": True},
    {"name": "components.grafanaViewer", "value": "true"},
]


def _render(
    self_managed: bool, parameters: list[dict[str, Any]], url: str = URL
) -> dict[str, dict[str, Any]]:
    """The chart's Applications by name, with the values a cluster's bootstrap passes."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    values = {"revision": "0123abc", "repoURL": url, "parameters": parameters}
    out = subprocess.run(
        ["helm", "template", "platform-root", str(CHART), "--values", "-",
         "--set", f"selfManaged={str(self_managed).lower()}"],
        input=json.dumps(values), capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return {d["metadata"]["name"]: d for d in yaml.safe_load_all(out) if d}


def test_off_renders_the_root_alone_with_what_cluster_sh_passed() -> None:
    apps = _render(False, PARAMETERS)
    assert list(apps) == ["platform"]
    assert apps["platform"]["spec"]["source"]["helm"]["parameters"] == PARAMETERS


def test_on_changes_nothing_in_the_root_of_a_cluster_that_is_what_git_says() -> None:
    assert _render(True, PARAMETERS)["platform"] == _render(False, PARAMETERS)["platform"]


def test_on_renders_the_bootstrap_as_git_has_it_less_the_cluster_s_own_values() -> None:
    """Server-side apply leaves a field it isn't sent alone: with one of these rendered, Argo
    CD would undo the revision the upgrade drill moves, or a cluster's architecture."""
    app = _render(True, PARAMETERS)["platform-bootstrap"]
    source = app["spec"]["source"]
    assert "targetRevision" not in source
    assert "valuesObject" not in source.get("helm", {})
    expected = json.loads(json.dumps(BOOTSTRAP["spec"]))
    del expected["source"]["targetRevision"], expected["source"]["helm"]
    assert app["spec"] == expected
    assert app["metadata"]["namespace"] == BOOTSTRAP["metadata"]["namespace"]


def test_the_bootstrap_survives_git_no_longer_rendering_it() -> None:
    metadata = _render(True, PARAMETERS)["platform-bootstrap"]["metadata"]
    annotations = metadata["annotations"]
    assert annotations["argocd.argoproj.io/sync-options"] == "Prune=false"
    assert "IgnoreExtraneous" in annotations["argocd.argoproj.io/compare-options"].split(",")
    # Deleted, it must not take the root with it.
    assert "finalizers" not in metadata


def test_git_s_bootstrap_can_still_take_the_next_change() -> None:
    """A valid spec that no longer reads this chart, or no longer syncs, would lock itself
    out: the fix would merge and never land. So the few fields that could do that are fixed."""
    spec = BOOTSTRAP["spec"]
    assert (ROOT / spec["source"]["path"]).resolve() == CHART
    linked = CHART / "files/platform-bootstrap.yaml"
    assert linked.resolve() == ROOT / "deploy/argocd/platform-bootstrap.yaml"
    assert spec["project"] == "platform"
    assert spec["destination"] == {
        "server": "https://kubernetes.default.svc",
        "namespace": "argocd",
    }
    assert spec["syncPolicy"]["automated"] == {"prune": False, "selfHeal": True}
    # Alone: Replace=true would write the object without the cluster's own values.
    assert spec["syncPolicy"]["syncOptions"] == ["ServerSideApply=true"]


def test_git_s_values_win_over_stale_ones_and_keep_their_place() -> None:
    stale = [
        {**p, "value": "old"} if p["name"] in ("components.argocd", "org", "repoURL") else p
        for p in PARAMETERS
    ]
    source = _render(True, stale, url="https://github.com/old/old.git")["platform"]["spec"][
        "source"
    ]
    assert source["repoURL"] == URL
    assert source["helm"]["parameters"] == PARAMETERS


def test_git_adds_a_value_the_cluster_was_never_passed() -> None:
    # 2026-12-14 (PT-281): the live root had no org or repoURL until the next `up`.
    parameters = _render(True, PARAMETERS[:1])["platform"]["spec"]["source"]["helm"]["parameters"]
    assert parameters[0] == PARAMETERS[0]
    assert {p["name"]: p["value"] for p in parameters[1:]} == {
        "components.argocd": "true",
        "org": ORG,
        "repoURL": URL,
    }


def test_cluster_sh_passes_the_same_fixed_parameters() -> None:
    """An install's first render has only cluster.sh's: every fixed value in root_params is
    git's too."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    body = script[script.index("\nroot_params() {") :]
    printf = next(line for line in body.splitlines() if "params=$(printf" in line)
    found = re.findall(r'\{"name":"([\w.-]+)","value":"([^"%]+)"\}', printf)
    fixed = yaml.safe_load((CHART / "values.yaml").read_text())["fixedParameters"]
    assert [(p["name"], p["value"]) for p in fixed] == found


def test_it_is_on() -> None:
    assert yaml.safe_load((CHART / "values.yaml").read_text())["selfManaged"] is True
