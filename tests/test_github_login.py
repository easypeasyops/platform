"""Signing in to Argo CD and Grafana with GitHub (PT-382), off unless `components.githubLogin`."""

import base64
import json
import os
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_cpu_budget import _application
from tests.test_platform import (
    CHART,
    FROM_PLATFORM_YAML,
    ORG,
    REPO,
    ROOT,
    VALUES,
    _chart_values,
    _render,
    _sources,
)

TEAM = "platform-admins"
ARGO = ("components.argocd=true",)
ON = (*ARGO, "components.githubLogin=true", f"githubLogin.adminTeam={TEAM}")
NAME = "argocd-github-login"
GRAFANA_SECRET = "grafana-github-login"  # noqa: S105 (a Secret's name)
ROLE_PATH = f"contains(groups[*], '@{ORG}/{TEAM}') && 'Admin' || 'Viewer'"
READABLE = {"applications", "applicationsets", "projects", "repositories", "clusters"}
# Argo CD's built-in roles: its readonly reads logs, which is why it can't be the default.
READONLY = (*READABLE, "certificates", "accounts", "gpgkeys", "logs")
BUILTIN = [f"p, role:readonly, {r}, get, *, allow" for r in READONLY] + [
    "g, role:admin, role:readonly",
    "p, role:admin, *, *, *, allow",
]


def _app(name: str, *sets: str) -> dict[str, Any]:
    apps = {a["metadata"]["name"]: a for a in _render(*sets)}
    assert name in apps, f"no {name} Application in the render"
    return apps[name]


def _values(name: str, *sets: str) -> dict[str, Any]:
    values: dict[str, Any] = _chart_values(_app(name, *sets)).get("valuesObject") or {}
    return values


def _include(*sets: str) -> str:
    sources = _sources(_app("monitoring", *sets))
    (source,) = [s for s in sources if s.get("path") == "deploy/secrets"]
    return str(source["directory"]["include"])


def _docs(path: str) -> dict[str, dict[str, Any]]:
    assert (ROOT / path).is_file(), f"no {path}"
    return {d["kind"]: d for d in yaml.safe_load_all((ROOT / path).read_text()) if d}


def _helm(*sets: str) -> subprocess.CompletedProcess[str]:
    _render()  # skips without helm
    args = [a for s in ("arch=amd64", *FROM_PLATFORM_YAML, *sets) for a in ("--set", s)]
    return subprocess.run(
        ["helm", "template", "platform", str(CHART), *args], capture_output=True, text=True
    )


def _permissions(rbac: dict[str, Any], *groups: str) -> list[list[str]]:
    """The `p` lines these groups hold: theirs, the default role's and every inherited one."""
    text = str(rbac.get("policy.csv", "")).splitlines() + BUILTIN
    lines = [[f.strip() for f in ln.split(",")] for ln in text if ln.strip()[:1] in ("p", "g")]
    subjects = {rbac.get("policy.default", ""), *groups}
    while new := {r[2] for r in lines if r[0] == "g" and r[1] in subjects} - subjects:
        subjects |= new
    return [r for r in lines if r[0] == "p" and r[1] in subjects]


def _can(rbac: dict[str, Any], group: str, resource: str, action: str) -> bool:
    asked = (resource, action, "default/shortly")
    effects = {
        line[5]
        for line in _permissions(rbac, group)
        if all(fnmatchcase(value, pattern) for value, pattern in zip(asked, line[2:5], strict=True))
    }
    return effects == {"allow"}


def _check_roles(rbac: dict[str, Any]) -> None:
    default = _permissions(rbac)
    assert {line[2] for line in default} == READABLE
    for _, _, resource, action, _, _ in default:
        assert action == "get", (resource, action)
        assert not any(fnmatchcase(x, resource) for x in ("logs", "exec")), resource
    member = f"{ORG}:another-team"
    assert _can(rbac, member, "applications", "get")
    for action in ("sync", "delete", "override", "action/apps/Deployment/restart", "create",
                   "update"):  # fmt: skip
        assert not _can(rbac, member, "applications", action), action
    assert not _can(rbac, member, "logs", "get")
    assert not _can(rbac, member, "exec", "create")
    for resource in (*READONLY, "exec"):
        for action in ("create", "update", "delete"):
            assert not _can(rbac, member, resource, action), (resource, action)
    assert _can(rbac, f"{ORG}:{TEAM}", "applications", "sync")
    assert not _can(rbac, f"other:{TEAM}", "applications", "sync")
    assert not _can(rbac, "", "applications", "sync")


def test_off_by_default_nothing_changes() -> None:
    """A merge reaches the cluster at once, and neither secret exists there yet."""
    assert VALUES["components"].get("githubLogin") is False
    assert VALUES.get("githubLogin") == {"adminTeam": ""}
    assert "github-login" not in {a["metadata"]["name"] for a in _render(*ARGO)}
    assert "valuesObject" not in _chart_values(_app("argocd", *ARGO))
    assert GRAFANA_SECRET not in _include()
    grafana = _values("monitoring").get("grafana", {})
    assert "envValueFrom" not in grafana
    assert "auth.github" not in grafana.get("grafana.ini", {})
    plain = _helm(*ARGO)
    assert plain.returncode == 0, plain.stderr
    assert _helm(*ARGO, f"githubLogin.adminTeam={TEAM}").stdout == plain.stdout


def test_on_without_an_admin_team_the_render_fails() -> None:
    """With no team, nobody signing in with GitHub could sync."""
    out = _helm(*ARGO, "components.githubLogin=true")
    assert out.returncode != 0
    assert "githubLogin.adminTeam: none set" in out.stderr


def test_argo_cd_signs_in_through_dex_and_keeps_its_admin() -> None:
    values = _values("argocd", *ON)
    assert values, "the argocd Application has no valuesObject"
    assert values["dex"]["enabled"] is True
    assert set(values["dex"]["resources"]["requests"]) >= {"cpu", "memory"}
    assert values["dex"]["resources"]["limits"]["memory"]
    cm = values["configs"]["cm"]
    assert cm["url"] == "http://{{ .Values.global.domain }}"
    dex = yaml.safe_load(cm["dex.config"])
    assert dex["expiry"] == {"idTokens": "24h"}
    (connector,) = dex["connectors"]
    assert (connector["type"], connector["id"]) == ("github", "github")
    assert connector.get("name"), "Dex refuses to start with a connector that has no name"
    config = connector["config"]
    assert config["clientID"] == f"${NAME}:client-id"
    assert config["clientSecret"] == f"${NAME}:client-secret"
    assert config["teamNameField"] == "slug"
    assert config["orgs"] == [{"name": ORG}]
    assert "loadAllGroups" not in config
    assert str(cm.get("users.anonymous.enabled", "false")).lower() == "false"
    assert str(cm.get("admin.enabled", "true")).lower() == "true"
    assert not [k for k in cm if k.startswith("accounts.")]


def test_an_org_member_only_reads_and_the_admin_team_syncs() -> None:
    values = _values("argocd", *ON)
    assert values, "the argocd Application has no valuesObject"
    _check_roles(values["configs"]["rbac"])


def test_the_github_login_application_syncs_on_its_own_in_wave_1() -> None:
    app = _app("github-login", *ON)
    assert app["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "1"
    assert app["spec"]["project"] == "platform"
    assert app["spec"]["destination"]["namespace"] == "argocd"
    (source,) = _sources(app)
    assert (source["repoURL"], source["path"], source["targetRevision"]) == (
        REPO,
        "deploy/github-login",
        "0123abc",
    )


def test_grafana_gives_admin_to_the_team_and_viewer_to_the_rest_of_the_org() -> None:
    grafana = _values("monitoring", *ON).get("grafana", {})
    ini = grafana.get("grafana.ini", {})
    assert "auth.github" in ini, "no GitHub sign-in for Grafana"
    github = ini["auth.github"]
    assert github["enabled"] is True
    assert github["allowed_organizations"] == ORG
    assert github["role_attribute_path"] == ROLE_PATH
    assert github["allow_assign_grafana_admin"] is False
    assert ini["auth"]["login_maximum_lifetime_duration"] == "1d"
    assert not {"client_id", "client_secret"} & set(github)
    kind = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())["grafana"]
    for values in (kind, grafana):
        settings = values.get("grafana.ini", {})
        assert settings.get("auth.anonymous", {}).get("enabled", False) is False
        assert settings.get("auth", {}).get("disable_login_form", False) is False
        env = json.dumps([values.get("env"), values.get("envValueFrom")])
        assert "GF_AUTH_ANONYMOUS" not in env
        assert "GF_AUTH_DISABLE_LOGIN_FORM" not in env
        assert "GF_AUTH_GITHUB_CLIENT_ID" not in json.dumps(values.get("env"))


def test_a_missing_secret_stops_neither_grafana_nor_argo_cds_sync() -> None:
    """Grafana's refs are optional and a `find` with no match still syncs; Argo CD's own sync
    waits on no secret at all."""
    env = _values("monitoring", *ON).get("grafana", {}).get("envValueFrom", {})
    for variable, key in (("ID", "client-id"), ("SECRET", "client-secret")):
        assert env.get(f"GF_AUTH_GITHUB_CLIENT_{variable}") == {
            "secretKeyRef": {"name": GRAFANA_SECRET, "key": key, "optional": True}
        }
    assert f"{GRAFANA_SECRET}.yaml" in _include(*ON)
    es = _docs(f"deploy/secrets/{GRAFANA_SECRET}.yaml")["ExternalSecret"]
    assert es["metadata"]["name"] == GRAFANA_SECRET
    assert es["metadata"]["namespace"] == "monitoring"
    assert es["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-1"
    assert es["spec"]["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": "platform"}
    assert es["spec"]["dataFrom"] == [{"find": {"name": {"regexp": f"^{GRAFANA_SECRET}$"}}}]
    assert "data" not in es["spec"]
    paths = [s.get("path", "") for s in _sources(_app("argocd", *ON))]
    assert not [p for p in paths if p.startswith(("deploy/github-login", "deploy/secrets"))]


def test_argo_cd_can_read_its_own_secret_and_no_other() -> None:
    docs = _docs("deploy/github-login/argocd.yaml")
    for kind in ("ServiceAccount", "Role", "RoleBinding"):
        meta = docs[kind]["metadata"]
        assert (meta["name"], meta["namespace"]) == (NAME, "secret-store")
    assert docs["Role"]["rules"] == [
        {"apiGroups": [""], "resources": ["secrets"], "resourceNames": [NAME], "verbs": ["get"]}
    ]
    assert docs["RoleBinding"]["roleRef"]["name"] == NAME
    assert docs["RoleBinding"]["subjects"] == [
        {"kind": "ServiceAccount", "name": NAME, "namespace": "secret-store"}
    ]
    store = docs["ClusterSecretStore"]
    assert store["metadata"]["name"] == NAME
    assert store["spec"]["conditions"] == [{"namespaces": ["argocd"]}]
    provider = store["spec"]["provider"]["kubernetes"]
    assert provider["remoteNamespace"] == "secret-store"
    assert provider["auth"]["serviceAccount"] == {"name": NAME, "namespace": "secret-store"}
    es = docs["ExternalSecret"]
    assert (es["metadata"]["name"], es["metadata"]["namespace"]) == (NAME, "argocd")
    assert es["spec"]["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": NAME}
    labels = es["spec"]["target"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/part-of"] == "argocd"  # or Argo CD can't read it
    assert set(es["spec"]["target"]["template"]["data"]) == {"client-id", "client-secret"}
    assert {d["remoteRef"]["key"] for d in es["spec"]["data"]} == {NAME}
    assert GRAFANA_SECRET not in json.dumps([docs, _values("argocd", *ON)])
    grafanas = _docs(f"deploy/secrets/{GRAFANA_SECRET}.yaml")
    assert NAME not in json.dumps([grafanas, _values("monitoring", *ON)])


def test_the_login_merges_with_the_viewer_and_tempo() -> None:
    sets = (*ON, "components.grafanaViewer=true", "components.traces=true")
    grafana = _values("monitoring", *sets)["grafana"]
    assert "extraContainers" in grafana
    assert grafana["datasources"]["tempo.yaml"]
    assert "auth.github" in grafana.get("grafana.ini", {})
    assert "envValueFrom" in grafana
    for name in ("grafana-viewer.yaml", f"{GRAFANA_SECRET}.yaml"):
        assert name in _include(*sets)


def _load(
    tmp_path: Path, tool: str, client_id: str, secret: str
) -> subprocess.CompletedProcess[str]:
    """scripts/load-github-login.sh with the fake Keychain, the answers on its stdin."""
    (tmp_path / "keychain").mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": f"{ROOT / 'tests/fake-keychain'}:{os.environ['PATH']}",
        "FAKE_KEYCHAIN": str(tmp_path / "keychain"),
        "USER": "me",
    }
    return subprocess.run(
        [str(ROOT / "scripts/load-github-login.sh"), tool],
        input=f"{client_id}\n{secret}\n",
        env=env,
        capture_output=True,
        text=True,
    )


SECRET = "0123456789abcdef" * 2 + "01234567"


@pytest.mark.parametrize("tool", ["argocd", "grafana"])
def test_the_loader_keeps_the_keys_in_keychain_and_prints_neither(
    tmp_path: Path, tool: str
) -> None:
    run = _load(tmp_path, tool, "Ov23liABCDEFGHIJKLMN", SECRET)
    assert run.returncode == 0, run.stderr
    assert SECRET not in run.stdout + run.stderr
    assert "Ov23li" not in run.stdout + run.stderr
    (item,) = (tmp_path / "keychain").iterdir()
    assert item.name.endswith(f"-app-env.{tool}-github-login.0")
    dotenv = base64.b64decode(item.read_text()).decode()
    assert dotenv == f"client-id=Ov23liABCDEFGHIJKLMN\nclient-secret={SECRET}\n"


@pytest.mark.parametrize(
    ("tool", "client_id", "secret"),
    [
        ("dex", "Ov23liABCDEFGHIJKLMN", SECRET),
        ("argocd", "", SECRET),
        ("argocd", "4154411", SECRET),  # the app's number, in its page's address
        ("argocd", "Ov23liABCDEFGHIJKLMN", ""),
        ("argocd", SECRET, "Ov23liABCDEFGHIJKLMN"),
        ("argocd", SECRET, SECRET),
    ],
    ids=["another tool", "no id", "the number", "no secret", "swapped", "the secret twice"],
)
def test_the_loader_refuses_what_is_not_a_key_and_saves_nothing(
    tmp_path: Path, tool: str, client_id: str, secret: str
) -> None:
    run = _load(tmp_path, tool, client_id, secret)
    assert run.returncode != 0
    assert SECRET not in run.stdout + run.stderr
    assert not list((tmp_path / "keychain").iterdir())


@pytest.mark.parametrize(
    ("has", "found"),
    [("argocd grafana", "foundfound"), ("argocd", "found"), ("", "")],
    ids=["both", "one", "none"],
)
def test_up_turns_the_login_on_only_with_both_tools_keys(
    tmp_path: Path, has: str, found: str
) -> None:
    """One tool's alone would leave the other with a button that fails."""
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        f'for t in {has}; do [[ " $* " != *" $t-github-login "* ]] || printf found; done\n'
    )
    kubectl.chmod(0o755)
    run = subprocess.run(
        ["bash", "-c", ". scripts/lib/app-env.sh; github_login_in_store ctx"],
        cwd=ROOT,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout == found
    script = (ROOT / "scripts/cluster.sh").read_text()
    assert 'found=$(github_login_in_store "$CONTEXT")\n' in script  # a failure stops `up`
    assert '[[ "$found" == foundfound ]]; then login=true' in script
    assert 'root_params "$slack" "$viewer" "$staging" "$copy" "$login"' in script
    assert "GITHUB_ADMIN_TEAM=$(platform_config github.adminTeam)" in script
    copied = (ROOT / "scripts/lib/app-env.sh").read_text()
    assert " argocd-github-login grafana-github-login; do" in copied


def test_a_failed_lookup_is_not_read_as_no_keys(tmp_path: Path) -> None:
    """One timeout during `up` would otherwise remove Dex and the button."""
    kubectl = tmp_path / "kubectl"
    kubectl.write_text('#!/usr/bin/env bash\n[[ " $* " != *" argocd-github-login "* ]]\n')
    kubectl.chmod(0o755)
    run = subprocess.run(
        ["bash", "-c", ". scripts/lib/app-env.sh; github_login_in_store ctx"],
        cwd=ROOT,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        check=False,
    )
    assert run.returncode != 0


@pytest.mark.integration
def test_the_real_charts_render_the_login(tmp_path: Path) -> None:
    """What the charts make of our values: their templates, merges and pod defaults."""

    def rendered(name: str, *sets: str) -> dict[tuple[str, str], dict[str, Any]]:
        docs = _application(_app(name, *sets), tmp_path)
        return {(d["kind"], d["metadata"]["name"]): d for d in docs}

    def dex(docs: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
        return [d for (k, n), d in docs.items() if k == "Deployment" and n.endswith("dex-server")]

    off = rendered("argocd", *ARGO)
    assert not dex(off)
    assert not off[("ConfigMap", "argocd-rbac-cm")]["data"].get("policy.default")

    argocd = rendered("argocd", *ON)
    _check_roles(argocd[("ConfigMap", "argocd-rbac-cm")]["data"])
    cm = argocd[("ConfigMap", "argocd-cm")]["data"]
    assert cm["url"] == "http://argocd.localhost:8090"
    assert cm["admin.enabled"] == "true"
    assert cm.get("users.anonymous.enabled", "false") == "false"
    (deployment,) = dex(argocd)
    pod = deployment["spec"]["template"]["spec"]
    for container in pod["containers"] + pod.get("initContainers", []):
        context = {**pod.get("securityContext", {}), **container.get("securityContext", {})}
        assert context["runAsNonRoot"] is True, container["name"]
        assert context["allowPrivilegeEscalation"] is False, container["name"]
        assert context["capabilities"]["drop"] == ["ALL"], container["name"]
        assert context["seccompProfile"]["type"] == "RuntimeDefault", container["name"]

    monitoring = rendered("monitoring", *ON)
    (ini,) = [
        d["data"]["grafana.ini"]
        for (kind, _), d in monitoring.items()
        if kind == "ConfigMap" and "grafana.ini" in d.get("data", {})
    ]
    assert ROLE_PATH in ini
