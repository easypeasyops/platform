"""Grafana's GitHub data source (PT-397), off unless `components.grafanaGithub`: the plugin,
the data source and its GitHub App's keys, from Keychain through the store."""

import base64
import json
import os
import re
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_front_door import _as_shipped
from tests.test_github_login import ON, _docs, _helm, _include, _values
from tests.test_platform import CHART, ORG, ROOT, VALUES
from tests.test_platform_config import ORG_USE
from tests.test_root_params import CLUSTER_SH, _function, _root_params

GITHUB = ("components.grafanaGithub=true",)
NAME = "grafana-github-app"
PLUGIN = "grafana-github-datasource@2.13.0"
KEYS = ("app-id", "installation-id", "private-key")
STORE_KEYS = ("app-id", "installation-id", "private-key-b64")
ENV = {f"GRAFANA_GITHUB_{key.upper().replace('-', '_')}": key for key in KEYS}
DATASOURCE = {
    "apiVersion": 1,
    "datasources": [
        {
            "name": "GitHub",
            "type": "grafana-github-datasource",
            "uid": "github",
            "jsonData": {
                "selectedAuthType": "github-app",
                "appId": "${GRAFANA_GITHUB_APP_ID}",
                "installationId": "${GRAFANA_GITHUB_INSTALLATION_ID}",
            },
            "secureJsonData": {"privateKey": "${GRAFANA_GITHUB_PRIVATE_KEY}"},
        }
    ],
}
APP_ENV = "scripts/lib/app-env.sh"
LOADER = ROOT / "scripts/load-grafana-github-app.sh"
APP_ID, INSTALLATION_ID = "1234567", "87654321"


def _refs(*sets: str) -> dict[str, object]:
    env: dict[str, object] = _values("monitoring", *sets).get("grafana", {}).get("envValueFrom", {})
    return env


def _ref(key: str) -> dict[str, object]:
    return {"secretKeyRef": {"name": NAME, "key": key, "optional": True}}


def test_off_by_default_the_github_data_source_changes_nothing() -> None:
    """PT-397: a merge reaches the cluster at once, and the App's keys aren't there yet."""
    assert VALUES["components"].get("grafanaGithub") is False
    grafana = _values("monitoring").get("grafana", {})
    assert "plugins" not in grafana
    assert "github.yaml" not in grafana.get("datasources", {})
    assert not set(ENV) & set(grafana.get("envValueFrom", {}))
    assert NAME not in _include()
    plain = _helm()
    assert plain.returncode == 0, plain.stderr
    assert _helm("components.grafanaGithub=false").stdout == plain.stdout


def test_on_the_monitoring_application_brings_the_app_s_external_secret() -> None:
    """PT-397."""
    assert f"{NAME}.yaml" in _include(*GITHUB)


def test_on_the_plugin_is_added_and_the_logs_plugin_keeps_its_pin() -> None:
    """PT-397: Helm replaces lists, so the template repeats kind's VictoriaLogs pin; this is
    what keeps the two equal."""
    kind = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    logs = kind["grafana"]["plugins"][0]
    assert logs.startswith("victoriametrics-logs-datasource@")
    assert _values("monitoring", *GITHUB).get("grafana", {}).get("plugins") == [logs, PLUGIN]


def test_on_grafana_has_a_github_data_source_that_signs_in_as_the_app() -> None:
    """PT-397: single `$`, so Grafana fills them in from its environment."""
    datasources = _values("monitoring", *GITHUB).get("grafana", {}).get("datasources", {})
    assert datasources.get("github.yaml") == DATASOURCE


def test_on_grafana_reads_the_app_s_keys_optionally_and_not_as_its_settings() -> None:
    """PT-397: a missing Secret mustn't stop Grafana, and a `GF_` name would be configuration."""
    env = _refs(*GITHUB)
    for variable, key in ENV.items():
        assert env.get(variable) == _ref(key), variable
    assert not [name for name in env if name.startswith("GF_")]


def test_the_data_source_merges_with_the_login_the_viewer_and_tempo() -> None:
    """PT-397: each optional piece of Grafana keeps the others'."""
    sets = (*ON, *GITHUB, "components.grafanaViewer=true", "components.traces=true")
    grafana = _values("monitoring", *sets).get("grafana", {})
    assert {"tempo.yaml", "github.yaml"} <= set(grafana.get("datasources", {}))
    login = {"GF_AUTH_GITHUB_CLIENT_ID", "GF_AUTH_GITHUB_CLIENT_SECRET"}
    assert login | set(ENV) <= set(grafana.get("envValueFrom", {}))
    assert "extraContainers" in grafana
    assert "auth.github" in grafana.get("grafana.ini", {})
    for name in ("grafana-viewer.yaml", "grafana-github-login.yaml", f"{NAME}.yaml"):
        assert name in _include(*sets)


def test_a_missing_app_key_does_not_stop_argo_cds_sync() -> None:
    """PT-397: a `find` with no match still syncs; a `data` reference would not."""
    docs = _docs(f"deploy/secrets/{NAME}.yaml")
    assert set(docs) == {"ExternalSecret"}
    es = docs["ExternalSecret"]
    assert es["metadata"]["name"] == NAME
    assert es["metadata"]["namespace"] == "monitoring"
    assert es["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-1"
    assert es["spec"]["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": "platform"}
    assert es["spec"]["dataFrom"] == [{"find": {"name": {"regexp": f"^{NAME}$"}}}]
    assert "data" not in es["spec"]
    assert es["spec"]["target"]["name"] == NAME
    data = es["spec"]["target"]["template"]["data"]
    assert set(data) == set(KEYS)
    assert "private-key-b64" in data["private-key"]
    assert "b64dec" in data["private-key"]


def _env(tmp_path: Path) -> dict[str, str]:
    """The fake Keychain (tests/fake-keychain), in `tmp_path`."""
    (tmp_path / "keychain").mkdir(exist_ok=True)
    return {
        **os.environ,
        "PATH": f"{ROOT / 'tests/fake-keychain'}:{os.environ['PATH']}",
        "FAKE_KEYCHAIN": str(tmp_path / "keychain"),
        "USER": "me",
    }


def test_up_copies_the_app_s_keys_from_keychain_into_the_store(tmp_path: Path) -> None:
    """PT-397: a rebuilt cluster gets them back with no step by hand."""
    env = _env(tmp_path)
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("#!/usr/bin/env bash\ncat >/dev/null\n")
    kubectl.chmod(0o755)
    env["PATH"] = f"{tmp_path}:{env['PATH']}"
    dotenv = tmp_path / "dotenv"
    dotenv.write_text("app-id=1\n")
    run = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; ROOT="$PWD"; . {APP_ENV}\n'
            f'app_env_to_keychain {NAME} "$1"; app_envs_to_store ctx',
            "bash",
            str(dotenv),
        ],
        cwd=ROOT,
        env=env,
        input="",
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert f"copied from Keychain into secret-store/{NAME}" in run.stdout


def _lookup(tmp_path: Path, kubectl_body: str) -> subprocess.CompletedProcess[str]:
    """grafana_github_in_store with a fake kubectl."""
    # Without this, "command not found" would pass for a failed lookup.
    assert "\ngrafana_github_in_store() {" in (ROOT / APP_ENV).read_text(), (
        f"no grafana_github_in_store in {APP_ENV}"
    )
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(f"#!/usr/bin/env bash\n{kubectl_body}\n")
    kubectl.chmod(0o755)
    return subprocess.run(
        ["bash", "-c", f". {APP_ENV}; grafana_github_in_store ctx"],
        cwd=ROOT,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )


def test_the_store_is_asked_for_all_three_of_the_app_s_keys(tmp_path: Path) -> None:
    """PT-397: one missing would leave a data source that can't sign in. The fake kubectl
    can't run the go-template, so the `and` over the three is read from what it was asked."""
    wanted = [
        "--context ctx",
        "-n secret-store get secret " + NAME,
        "--ignore-not-found",
        "{{if and ",
        *(f'(index .data "{key}")' for key in STORE_KEYS),
        "}}found{{end}}",
    ]
    checks = "\n".join(f"""[[ "$*" == *'{w}'* ]] || exit 0""" for w in wanted)
    run = _lookup(tmp_path, f"{checks}\nprintf found")
    assert run.returncode == 0, run.stderr
    assert run.stdout == "found"


def test_a_store_without_the_app_s_keys_finds_nothing(tmp_path: Path) -> None:
    """PT-397."""
    run = _lookup(tmp_path, "true")
    assert run.returncode == 0, run.stderr
    assert run.stdout == ""


def test_a_failed_lookup_of_the_app_s_keys_fails(tmp_path: Path) -> None:
    """PT-397: not the same answer as "no keys"."""
    run = _lookup(tmp_path, "exit 1")
    assert run.returncode != 0
    assert run.stdout == ""


@pytest.mark.parametrize(
    ("args", "on"),
    [(("false",) * 4 + ("true",), True), (("false",) * 5, False), ((), False)],
    ids=["true", "false", "absent"],
)
def test_the_github_data_source_is_a_parameter_of_the_root_only_when_asked_for(
    tmp_path: Path, args: tuple[str, ...], on: bool
) -> None:
    """PT-397: components.grafanaGithub=true is root_params' sixth argument."""
    params = _root_params(tmp_path, *args)
    found = [p for p in params if "grafanaGithub" in str(p["name"])]
    assert found == ([{"name": "components.grafanaGithub", "value": "true"}] if on else [])


def test_up_turns_the_data_source_on_only_with_monitoring_and_the_keys() -> None:
    """PT-397."""
    platform = _function(CLUSTER_SH.read_text(), "platform")
    # On a line of its own: inside the `if`, a failed lookup would read as "no key".
    assert 'found=$(grafana_github_in_store "$CONTEXT")\n' in platform
    assert 'if on MONITORING && [[ -n "$found" ]]; then github=true; fi' in platform
    assert "github=false" in platform
    assert 'root_params "$slack" "$viewer" "$staging" "$copy" "$login" "$github"' in platform


def _pem() -> str:
    """A PEM in shape only: random bytes, long enough for two Keychain pieces."""
    body = "\n".join(textwrap.wrap(base64.b64encode(os.urandom(1600)).decode(), 64))
    label = "RSA PRIVATE" + " KEY"
    return f"-----BEGIN {label}-----\n{body}\n-----END {label}-----\n"


def _load(
    tmp_path: Path, app_id: str, installation_id: str, *args: str
) -> subprocess.CompletedProcess[str]:
    """The loader with the fake Keychain, the two IDs on its stdin."""
    env = _env(tmp_path)
    assert LOADER.is_file(), f"no {LOADER.relative_to(ROOT)}"
    return subprocess.run(
        [str(LOADER), *args],
        input=f"{app_id}\n{installation_id}\n",
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )


def _secrets_of(pem: str) -> list[str]:
    """What the loader must never print: a line of the key, and the start of its base64 and of
    its body's."""
    return [pem.splitlines()[1], base64.b64encode(pem.encode()).decode()[40:120]]


def test_the_app_loader_keeps_the_ids_and_key_in_keychain_and_prints_no_key(
    tmp_path: Path,
) -> None:
    """PT-397."""
    pem = _pem()
    (tmp_path / "app.pem").write_text(pem)
    run = _load(tmp_path, APP_ID, INSTALLATION_ID, "app.pem")
    assert run.returncode == 0, run.stderr
    for secret in _secrets_of(pem):
        assert secret not in run.stdout + run.stderr
    items = sorted((tmp_path / "keychain").iterdir(), key=lambda p: int(p.suffix[1:]))
    assert items, "nothing saved in Keychain"
    for i, item in enumerate(items):
        assert item.name.endswith(f"-app-env.{NAME}.{i}")
    dotenv = base64.b64decode("".join(p.read_text().strip() for p in items)).decode()
    key = base64.b64encode(pem.encode()).decode()
    assert dotenv == (
        f"app-id={APP_ID}\ninstallation-id={INSTALLATION_ID}\nprivate-key-b64={key}\n"
    )


@pytest.mark.parametrize(
    ("app_id", "installation_id", "args", "content"),
    [
        ("Iv23liABCDEF", INSTALLATION_ID, ("app.pem",), "key"),
        ("", INSTALLATION_ID, ("app.pem",), "key"),
        (APP_ID, "12ab", ("app.pem",), "key"),
        (APP_ID, "", ("app.pem",), "key"),
        (APP_ID, INSTALLATION_ID, ("missing.pem",), "key"),
        (APP_ID, INSTALLATION_ID, ("app.pem",), "no header"),
        (APP_ID, INSTALLATION_ID, (), "key"),
    ],
    ids=[
        "app id not a number",
        "no app id",
        "installation id not a number",
        "no installation id",
        "no such file",
        "not a private key",
        "no file argument",
    ],
)
def test_the_app_loader_refuses_bad_input_and_saves_nothing(
    tmp_path: Path, app_id: str, installation_id: str, args: tuple[str, ...], content: str
) -> None:
    """PT-397."""
    pem = _pem()
    body = pem if content == "key" else "".join(pem.splitlines(keepends=True)[1:-1])
    (tmp_path / "app.pem").write_text(body)
    run = _load(tmp_path, app_id, installation_id, *args)
    assert run.returncode != 0
    # Of the file as written: without its header, its base64 isn't the full PEM's.
    written = [pem.splitlines()[1], base64.b64encode(body.encode()).decode()[40:120]]
    for secret in written:
        assert secret not in run.stdout + run.stderr
    assert not list((tmp_path / "keychain").iterdir())


CI_DASHBOARD = CHART / "files/ci-dashboard.json"
GITHUB_SOURCE = {"type": "grafana-github-datasource", "uid": "github"}
# The plugin returns nothing, without an error, for an option it doesn't know.
OPTION_KEYS = {
    "Workflow_Runs": {"workflow", "branch"},
    "Workflow_Usage": {"workflow"},
    "Check_Runs": {"gitRef", "checkName", "status", "filter"},
    "Workflows": {"timeField"},
}


def _ci_dashboard() -> dict[str, Any]:
    assert CI_DASHBOARD.is_file(), f"no {CI_DASHBOARD.relative_to(ROOT)}"
    dashboard: dict[str, Any] = json.loads(CI_DASHBOARD.read_text())
    return dashboard


def _panels(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    """Every panel, those folded inside a row included; the rows themselves aren't panels."""
    panels = [p for top in dashboard["panels"] for p in (top, *top.get("panels", []))]
    return [p for p in panels if p["type"] != "row"]


def _github_targets(dashboard: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [
        (panel, target)
        for panel in _panels(dashboard)
        for target in panel.get("targets", [])
        if target.get("datasource") == GITHUB_SOURCE
    ]


def test_the_ci_dashboard_is_read_only_and_asks_github_only_when_opened() -> None:
    """PT-397: no refresh, so GitHub's rate limit is spent only by someone looking."""
    dashboard = _ci_dashboard()
    assert (dashboard["uid"], dashboard["title"]) == ("ci", "CI")
    assert dashboard["editable"] is False
    assert dashboard.get("refresh", "") == ""
    assert dashboard["time"] == {"from": "now-2d", "to": "now"}
    urls = [link.get("url") for link in dashboard["links"]]
    assert "docs/RUNBOOK.md#github-in-grafana" in urls


def test_the_ci_dashboard_picks_a_repository_workflow_and_branch() -> None:
    """PT-397: the org is the chart's to fill in; the repositories are GitHub's to list."""
    variables = {v["name"]: v for v in _ci_dashboard()["templating"]["list"]}
    assert set(variables) == {"org", "repository", "workflow", "branch"}
    org = variables["org"]
    assert (org["type"], org["hide"], org["query"]) == ("constant", 2, "<org>")
    repository = variables["repository"]
    assert repository["type"] == "query"
    assert repository["datasource"]["uid"] == "github"
    assert repository["query"] == {
        "queryType": "Repositories",
        "owner": "$org",
        "repository": "",
        "key": "name",
        "field": "name",
    }
    for name, value in (("workflow", "ci.yml"), ("branch", "main")):
        assert (variables[name]["type"], variables[name]["query"]) == ("textbox", value), name
    assert not ORG_USE.findall(CI_DASHBOARD.read_text()), "write <org>, not the org"


def test_the_ci_dashboard_pages_github_for_the_runs_once() -> None:
    """PT-397: one panel queries the runs; the others that show them reuse its answer."""
    dashboard = _ci_dashboard()
    runs = [p for p, t in _github_targets(dashboard) if t["queryType"] == "Workflow_Runs"]
    assert len(runs) == 1
    for panel in _panels(dashboard):
        for target in panel.get("targets", []):
            if target.get("datasource") == GITHUB_SOURCE:
                assert (target["owner"], target["repository"]) == ("$org", "$repository")
            else:
                assert target["datasource"]["uid"] == "-- Dashboard --", panel["title"]
                assert target["panelId"] == runs[0]["id"], panel["title"]


def test_the_ci_dashboard_s_queries_use_options_the_plugin_knows() -> None:
    """PT-397: an unknown key, `ref` for `gitRef`, would show an empty panel and no error."""
    targets = [t for _, t in _github_targets(_ci_dashboard())]
    assert {t["queryType"] for t in targets} == set(OPTION_KEYS)
    for target in targets:
        kind, options = target["queryType"], target.get("options", {})
        assert set(options) <= OPTION_KEYS[kind], kind
        if kind == "Workflow_Runs":
            assert options == {"workflow": "$workflow", "branch": "$branch"}
        elif kind == "Workflow_Usage":
            assert options == {"workflow": "$workflow"}
        elif kind == "Check_Runs":
            assert options.get("gitRef") == "heads/$branch"


def test_each_ci_dashboard_panel_has_its_own_id_and_says_what_it_shows() -> None:
    """PT-397: the panels that reuse the runs find them by id."""
    panels = _panels(_ci_dashboard())
    assert panels
    ids = [p["id"] for p in panels]
    assert len(ids) == len(set(ids))
    assert not [p.get("title") for p in panels if not p.get("description", "").strip()]


def _ci_config_maps(*sets: str) -> list[dict[str, Any]]:
    run = _helm(*sets)
    assert run.returncode == 0, run.stderr
    return [
        d
        for d in yaml.safe_load_all(run.stdout)
        if d and d["kind"] == "ConfigMap" and d["metadata"]["name"] == "ci-dashboard"
    ]


@pytest.mark.parametrize("org", [ORG, "acme-co"])
def test_the_ci_dashboard_ships_only_with_the_data_source_and_monitoring(org: str) -> None:
    """PT-397: without the data source every panel would fail; the org is the chart's."""
    found = _ci_config_maps(*GITHUB, f"org={org}")
    assert len(found) == 1, "no ci-dashboard ConfigMap"
    (config_map,) = found
    assert config_map["metadata"]["namespace"] == "argocd"
    assert config_map["metadata"]["labels"]["grafana_dashboard"] == "1"
    assert set(config_map["data"]) == {"ci.json"}
    shipped = _as_shipped("ci-dashboard.json").replace("<org>", org)
    assert json.loads(config_map["data"]["ci.json"]) == json.loads(shipped)
    assert not _ci_config_maps(f"org={org}")
    assert not _ci_config_maps(*GITHUB, f"org={org}", "components.monitoring=false")


def test_the_runbook_s_github_section_links_the_ci_dashboard() -> None:
    """PT-397."""
    kind = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    link = f"{kind['grafana']['grafana.ini']['server']['root_url']}/d/ci"
    # Without its code blocks, whose `# ` comments would read as headings.
    runbook = re.sub(r"(?ms)^\s*```.*?^\s*```", "", (ROOT / "docs/RUNBOOK.md").read_text())
    heading = re.search(r"(?m)^(#+) GitHub in Grafana$", runbook)
    assert heading
    rest = runbook[heading.end() :]
    section = re.split(rf"(?m)^#{{1,{len(heading[1])}}} ", rest)[0]
    assert re.search(rf"{re.escape(link)}(?![\w-])", section), f"the section doesn't link {link}"
