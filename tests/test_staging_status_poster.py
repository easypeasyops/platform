"""The in-cluster poster of deploy/<app>-staging (PT-353; deploy/platform/staging-status/). A
throwaway git repo and in-memory statuses stand in for GitHub; the chart is rendered with helm.
Nothing reaches a cluster or GitHub.
"""

import importlib.util
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.test_platform import REPO, _render

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "deploy/platform/staging-status"
CHART_REPO = "oci://ghcr.io/acme/charts/service"
APP = "acme-staging-status"
OLD, NEW, OTHER = ("sha256:" + c * 64 for c in "123")
VALUES = {
    "org": "acme",
    "repo": "acme/plat",
    "app": APP,
    "appId": "1",
    "installationId": "2",
}


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def poster() -> Any:
    return _load("staging_status_poster", DIR / "poster.py")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD").strip()


def _pin(repo: Path, app: str, digest: str, version: str = "1.0.0") -> str:
    path = repo / f"apps/{app}/envs/staging.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"app: {app}\nchart:\n  version: {version}\n  digest: {digest}\n")
    return _commit(repo, f"{app} {version} {digest[:12]}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


@pytest.fixture
def github(poster: Any, repo: Path) -> Any:
    """poster.GitHub with `request` answered from `repo` and `statuses`."""

    class Fake(poster.GitHub):  # type: ignore[misc,name-defined,unused-ignore]
        def __init__(self) -> None:
            super().__init__("acme/plat", "token", APP)
            self.statuses: dict[str, list[dict[str, Any]]] = {}
            self.posts: list[tuple[str, dict[str, Any]]] = []
            self.errors: dict[str, int] = {}  # a path fragment: the HTTP status it gets

        def request(
            self, method: str, path: str, body: dict[str, Any] | None = None, accept: str = ""
        ) -> bytes:
            url = urllib.parse.urlsplit(path)
            query = dict(urllib.parse.parse_qsl(url.query))
            where = urllib.parse.unquote(url.path).removeprefix("/repos/acme/plat/")
            assert where != url.path, path

            def error(code: int) -> urllib.error.HTTPError:
                return urllib.error.HTTPError(path, code, "no", Message(), io.BytesIO(b""))

            for fragment, code in self.errors.items():
                if fragment in urllib.parse.unquote(path):
                    raise error(code)
            parts = where.split("/")
            if method == "POST" and parts[0] == "statuses":
                assert body is not None
                self.posts.append((parts[1], body))
                status = {**body, "creator": {"login": f"{APP}[bot]"}}
                self.statuses.setdefault(parts[1], []).insert(0, status)
                return b"{}"
            assert method == "GET", (method, path)
            if where == "commits":
                log = _git(repo, "log", "--format=%H", query["sha"], "--", query["path"]).split()
                log = log[: int(query.get("per_page", "30"))]
                return json.dumps([{"sha": sha} for sha in log]).encode()
            if parts[0] == "contents":
                spec = f"{query['ref']}:{where.removeprefix('contents/')}"
                shown = subprocess.run(
                    ["git", "-C", str(repo), "show", spec], capture_output=True, check=False
                )
                if shown.returncode:
                    raise error(404)
                return shown.stdout
            assert parts[0] == "commits", path
            assert parts[2] == "statuses", path
            return json.dumps(self.statuses.get(parts[1], [])).encode()

    return Fake()


def _application(
    name: str, sync: str = "Synced", health: str = "Healthy", suspended: bool = False
) -> dict[str, Any]:
    chart: dict[str, Any] = {"repoURL": CHART_REPO, "chart": "service"}
    if suspended:
        chart["helm"] = {"parameters": [{"name": "suspended", "value": "true"}]}
    return {
        "metadata": {"name": name},
        "spec": {"sources": [chart, {"repoURL": "https://github.com/acme/plat.git"}]},
        "status": {
            "sync": {"status": sync, "revisions": [NEW, "3438e28" * 5]},
            "health": {"status": health},
        },
    }


@pytest.mark.parametrize(
    ("sync", "health"),
    [
        ("Synced", "Degraded"),
        ("Synced", "Progressing"),
        ("Synced", "Missing"),
        ("OutOfSync", "Healthy"),
    ],
)
def test_a_staging_not_synced_and_healthy_gets_no_status(
    poster: Any, github: Any, repo: Path, sync: str, health: str
) -> None:
    _pin(repo, "shortly", NEW)
    applications = {"items": [_application("shortly-staging", sync, health)]}
    _, ok = poster.run(applications, CHART_REPO, github)
    assert ok
    assert github.posts == []


def test_a_synced_and_healthy_staging_gets_one_status_on_its_pin_commit(
    poster: Any, github: Any, repo: Path
) -> None:
    _pin(repo, "shortly", OLD)
    pinned = _pin(repo, "shortly", NEW)
    _pin(repo, "shortly", NEW, version="1.0.1")  # keeps the digest: not the pin
    applications = {"items": [_application("shortly-staging")]}
    assert poster.healthy_charts(applications, CHART_REPO) == {"shortly": NEW}
    lines, ok = poster.run(applications, CHART_REPO, github)
    assert ok, lines
    ((sha, body),) = github.posts
    assert sha == pinned
    assert body["state"] == "success"
    assert body["context"] == "deploy/shortly-staging"
    assert body["description"]


@pytest.mark.parametrize(
    "application",
    [_application("shortly-prod"), _application("shortly-staging", suspended=True)],
    ids=["prod", "suspended"],
)
def test_prod_and_a_suspended_staging_get_no_status(
    poster: Any, github: Any, repo: Path, application: dict[str, Any]
) -> None:
    _pin(repo, "shortly", NEW)
    poster.run({"items": [application]}, CHART_REPO, github)
    assert github.posts == []


def test_the_chart_digest_comes_from_the_chart_source_not_its_position(poster: Any) -> None:
    application = _application("shortly-staging")
    application["spec"]["sources"].reverse()
    application["status"]["sync"]["revisions"].reverse()
    assert poster.healthy_charts({"items": [application]}, CHART_REPO) == {"shortly": NEW}


def test_the_pin_commit_is_the_one_the_prod_pin_check_finds(
    poster: Any, github: Any, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    check: Any = _load("check_prod_follows", ROOT / "scripts/check-prod-follows-staging.py")
    monkeypatch.chdir(repo)
    path = Path("apps/shortly/envs/staging.yaml")

    def agree(digest: str) -> str | None:
        expected: str | None = next(iter(check.pin_commits("main", path, digest)), None)
        assert poster.pin_commit(github, "shortly", digest) == expected
        return expected

    first = _pin(repo, "shortly", NEW)
    back = _pin(repo, "shortly", OLD)
    assert agree(NEW) == first  # moved away
    again = _pin(repo, "shortly", NEW)
    _pin(repo, "shortly", NEW, version="1.0.1")  # a later edit that keeps the digest
    assert agree(NEW) == again
    assert agree(OLD) == back
    assert agree(OTHER) is None
    (repo / path).unlink()
    _commit(repo, "staging removed")
    assert agree(NEW) == again


def test_the_apps_own_status_is_not_posted_again_but_anothers_does_not_count(
    poster: Any, github: Any, repo: Path
) -> None:
    pinned = _pin(repo, "shortly", NEW)
    applications = {"items": [_application("shortly-staging")]}
    poster.run(applications, CHART_REPO, github)
    poster.run(applications, CHART_REPO, github)
    assert len(github.posts) == 1
    github.statuses[pinned] = [
        {"context": "deploy/shortly-staging", "state": "success", "creator": {"login": "someone"}}
    ]
    poster.run(applications, CHART_REPO, github)
    assert len(github.posts) == 2


def _two_apps(repo: Path) -> dict[str, Any]:
    _pin(repo, "deploybot", NEW)
    _pin(repo, "shortly", NEW)
    return {"items": [_application("deploybot-staging"), _application("shortly-staging")]}


def test_one_apps_github_error_does_not_stop_the_others(
    poster: Any, github: Any, repo: Path
) -> None:
    applications = _two_apps(repo)
    github.errors = {"apps/deploybot/": 500}
    lines, ok = poster.run(applications, CHART_REPO, github)
    assert not ok, lines
    assert [body["context"] for _, body in github.posts] == ["deploy/shortly-staging"]


def test_an_expired_token_is_said_and_is_no_failure(poster: Any, github: Any, repo: Path) -> None:
    applications = _two_apps(repo)
    github.errors = {"/repos/": 401}
    lines, ok = poster.run(applications, CHART_REPO, github)
    assert ok, lines
    assert any("401" in line or "token" in line.lower() for line in lines), lines
    assert github.posts == []


def test_no_answer_from_github_ends_the_pass_as_a_failure(
    poster: Any, github: Any, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each call waits a minute for an answer: trying every app would outlast the Job's deadline,
    and a killed run logs nothing."""
    applications = _two_apps(repo)
    calls: list[Any] = []

    def unreachable(*args: Any, **_: Any) -> bytes:
        calls.append(args)
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(github, "request", unreachable)
    lines, ok = poster.run(applications, CHART_REPO, github)
    assert not ok
    assert len(calls) == 1
    assert "no answer from GitHub" in lines[-1]


def _helm(values: dict[str, str]) -> subprocess.CompletedProcess[str]:
    assert (DIR / "Chart.yaml").is_file(), f"no chart in {DIR}"
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    sets = [arg for k, v in values.items() for arg in ("--set-string", f"{k}={v}")]
    return subprocess.run(
        ["helm", "template", "staging-status", str(DIR), "--namespace", "monitoring", *sets],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def docs() -> list[dict[str, Any]]:
    out = _helm(VALUES)
    assert out.returncode == 0, out.stderr
    return [d for d in yaml.safe_load_all(out.stdout) if d]


def _one(docs: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    (found,) = (d for d in docs if d["kind"] == kind)
    return found


def _secret_names(node: Any) -> set[str]:
    """Every Secret a pod spec refers to: volumes, projected sources, env, envFrom, pulls."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "secret" and isinstance(value, dict):
                found.add(value.get("secretName") or value["name"])
            elif key in ("secretKeyRef", "secretRef"):
                found.add(value["name"])
            elif key == "imagePullSecrets":
                found |= {s["name"] for s in value}
            found |= _secret_names(value)
    elif isinstance(node, list):
        for item in node:
            found |= _secret_names(item)
    return found


def test_the_role_only_lists_argo_cd_applications(docs: list[dict[str, Any]]) -> None:
    role = _one(docs, "Role")
    assert role["metadata"]["namespace"] == "argocd"
    assert role["rules"] == [
        {"apiGroups": ["argoproj.io"], "resources": ["applications"], "verbs": ["list"]}
    ]
    assert not [d for d in docs if d["kind"].startswith("ClusterRole")]


def test_the_pods_reach_only_dns_the_api_server_and_public_https(
    docs: list[dict[str, Any]],
) -> None:
    pod = _one(docs, "CronJob")["spec"]["jobTemplate"]["spec"]["template"]
    policy = _one(docs, "NetworkPolicy")["spec"]
    selected = policy["podSelector"]["matchLabels"]
    assert selected
    assert selected.items() <= pod["metadata"]["labels"].items()
    assert sorted(policy["policyTypes"]) == ["Egress", "Ingress"]
    assert not policy.get("ingress")
    seen = set()
    for rule in policy["egress"]:
        (port,) = {p["port"] for p in rule["ports"]}
        seen.add(port)
        if port == 53:
            continue
        assert port in (6443, 443), rule
        assert rule["to"], rule
        for peer in rule["to"]:
            assert list(peer) == ["ipBlock"], rule
            if port == 443:
                network = ipaddress.ip_network(peer["ipBlock"]["cidr"])
                assert network.prefixlen > 0, network
                for private in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
                    assert not network.overlaps(ipaddress.ip_network(private)), network
    assert seen == {53, 6443, 443}


def test_the_pod_holds_the_token_never_the_private_key(docs: list[dict[str, Any]]) -> None:
    cron = _one(docs, "CronJob")
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert _secret_names(pod) == {"staging-status-token"}
    assert "staging-status-key" not in json.dumps(cron)


def test_the_token_can_only_write_this_repos_statuses(docs: list[dict[str, Any]]) -> None:
    spec = _one(docs, "GithubAccessToken")["spec"]
    assert spec["permissions"] == {"statuses": "write"}
    assert spec["repositories"] == ["plat"]


def test_the_container_is_locked_down_and_small(docs: list[dict[str, Any]]) -> None:
    pod = _one(docs, "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    requests = container["resources"]["requests"]
    assert requests["memory"].endswith("Mi")
    assert int(requests["memory"].removesuffix("Mi")) <= 32
    cpu = str(requests["cpu"])
    assert cpu.endswith("m")
    assert int(cpu.removesuffix("m")) <= 10
    assert container["resources"]["limits"]["memory"]


@pytest.mark.parametrize("missing", list(VALUES))
def test_a_render_without_a_value_fails_naming_it(missing: str) -> None:
    out = _helm(VALUES | {missing: ""})
    assert out.returncode != 0
    assert re.search(rf"\b{missing}\b", out.stderr), out.stderr


def test_argo_cd_installs_the_poster_only_when_the_component_is_on() -> None:
    def posters(*sets: str) -> list[dict[str, Any]]:
        return [a for a in _render(*sets) if a["metadata"]["name"] == "staging-status"]

    assert posters() == []
    (app,) = posters(
        "components.stagingStatus=true",
        f"stagingStatus.app={APP}",
        "stagingStatus.appId=1",
        "stagingStatus.installationId=2",
    )
    spec = app["spec"]
    sources = spec.get("sources") or [spec["source"]]
    assert "deploy/platform/staging-status" in [s.get("path") for s in sources]
    assert spec["destination"]["namespace"] == "monitoring"
    assert spec["project"] == "platform"
    project = yaml.safe_load((ROOT / "deploy/argocd/platform-project.yaml").read_text())["spec"]
    assert {s["repoURL"] for s in sources} <= set(project["sourceRepos"]) | {REPO}
