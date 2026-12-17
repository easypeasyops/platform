"""scripts/cluster.sh's root_params (PT-316): the platform root's Helm parameters.

cluster.sh runs a subcommand when sourced (no argument: usage, exit 2), so the functions
root_params uses are cut out of the file and run in a shell of their own, with a fake kubectl.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLUSTER_SH = ROOT / "scripts/cluster.sh"


def _function(text: str, name: str) -> str:
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    if lines[start].endswith("}"):
        return lines[start]
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start : end + 1])


def _root_params(tmp_path: Path, **env: str) -> list[dict[str, object]]:
    """root_params false, on a cloud's install (CLUSTER_OUTPUTS and Argo CD's apps), with a
    kubectl that says the node is amd64 and `env` over the environment."""
    text = CLUSTER_SH.read_text()
    names = ("on", "bool", "apps_in_chart", "root_params")
    functions = "\n".join(_function(text, n) for n in names)
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("#!/usr/bin/env bash\necho amd64\n")
    kubectl.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k != "STAGING_REPLICAS"}
    run = subprocess.run(
        [
            "bash",
            "-c",
            f"set -euo pipefail\n{functions}\n"
            "GITHUB_ORG=org PLATFORM_REPO_URL=https://github.com/org/platform.git\n"
            "root_params false",
        ],
        env={
            **base,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
            "CLUSTER_OUTPUTS": "outputs.json",
            "ARGOCD_APPS": "1",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    params: list[dict[str, object]] = json.loads(run.stdout)
    return params


def test_staging_replicas_become_an_app_values_parameter_of_the_root(tmp_path: Path) -> None:
    """The parameter reaches the platform chart's appValues, as a number (no forceString: Argo
    CD's `--set`, and precreate_crds', read 1 as an integer; a string would make the chart's
    shortly-staging values say "1")."""
    params = _root_params(tmp_path, STAGING_REPLICAS="1")
    assert {"name": "appValues.shortly-staging.replicaCount", "value": "1"} in params
    assert {"name": "components.apps", "value": "true"} in params


@pytest.mark.parametrize("env", [{}, {"STAGING_REPLICAS": ""}], ids=["unset", "empty"])
def test_no_staging_replicas_leaves_the_root_without_the_parameter(
    tmp_path: Path, env: dict[str, str]
) -> None:
    params = _root_params(tmp_path, **env)
    assert not [p for p in params if str(p["name"]).startswith("appValues")]
