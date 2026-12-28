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


def _root_params(tmp_path: Path, *args: str, **env: str) -> list[dict[str, object]]:
    """root_params false `args`, on a cloud's install (CLUSTER_OUTPUTS and Argo CD's apps),
    with a kubectl that says the node is amd64 and `env` over the environment."""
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
            f"root_params false {' '.join(args)}",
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


@pytest.mark.parametrize(
    ("args", "on"),
    [(("true",), True), (("false",), False), ((), False)],
    ids=["true", "false", "absent"],
)
def test_the_viewer_is_a_parameter_of_the_root_only_when_asked_for(
    tmp_path: Path, args: tuple[str, ...], on: bool
) -> None:
    """PT-345: components.grafanaViewer=true only where the store has the viewer's password,
    which cluster.sh's platform() passes as root_params' second argument."""
    params = _root_params(tmp_path, *args)
    viewer = [p for p in params if "grafanaViewer" in str(p["name"])]
    assert viewer == ([{"name": "components.grafanaViewer", "value": "true"}] if on else [])


@pytest.mark.parametrize(
    ("args", "on"),
    [(("false", "true"), True), (("false", "false"), False), ((), False)],
    ids=["true", "false", "absent"],
)
def test_the_staging_status_poster_comes_with_its_app_only_when_asked_for(
    tmp_path: Path, args: tuple[str, ...], on: bool
) -> None:
    """PT-353: components.stagingStatus=true only where the store has the GitHub App's key, with
    the App platform.yaml names; its IDs as strings, or Helm would print them as floats."""
    env = {"STAGING_APP": "x-status", "STAGING_APP_ID": "12", "STAGING_INSTALLATION_ID": "34"}
    params = _root_params(tmp_path, *args, **env)
    found = [p for p in params if "stagingStatus" in str(p["name"])]
    assert found == (
        [
            {"name": "components.stagingStatus", "value": "true"},
            {"name": "stagingStatus.app", "value": "x-status", "forceString": True},
            {"name": "stagingStatus.appId", "value": "12", "forceString": True},
            {"name": "stagingStatus.installationId", "value": "34", "forceString": True},
        ]
        if on
        else []
    )


def test_platform_asks_the_store_for_the_app_s_key_and_reads_platform_yaml() -> None:
    script = CLUSTER_SH.read_text()
    assert "STAGING_APP_ID=$(platform_config stagingStatus.appId)" in script
    assert 'root_params "$slack" "$viewer" "$staging"' in _function(script, "platform")
    lookup = _function(script, "staging_key_in_store")
    loader = (ROOT / "scripts/load-staging-status-key.sh").read_text()
    for name in ("staging-status", "private-key"):
        assert name in lookup
        assert name in loader


@pytest.mark.parametrize(
    ("args", "on"),
    [(("false",) * 3 + ("true",), True), (("false",) * 4, False), ((), False)],
    ids=["true", "false", "absent"],
)
def test_the_github_login_comes_with_its_admin_team_only_when_asked_for(
    tmp_path: Path, args: tuple[str, ...], on: bool
) -> None:
    """PT-382: components.githubLogin=true only where the store has both tools' OAuth apps."""
    params = _root_params(tmp_path, *args, GITHUB_ADMIN_TEAM="admins")
    found = [p for p in params if "githubLogin" in str(p["name"])]
    assert found == (
        [
            {"name": "components.githubLogin", "value": "true"},
            {"name": "githubLogin.adminTeam", "value": "admins", "forceString": True},
        ]
        if on
        else []
    )
