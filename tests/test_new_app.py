"""scripts/new-app.py end to end, against a fake GitHub (tests/fake_github.py).

The template repo, the app's repo and the platform's are bare git repos in a temporary
directory; gh, uv and kubectl are fakes on PATH. new-app.py runs from a temporary platform checkout
holding the files it and check-apps.py use, so its worktrees, branches and pushes stay
there. No network, no Docker: a broken onboarding fails here, not on the next real app.

The template repo is a model of easypeasyops/app-template (TEMPLATE): the layout new-app.py's
docstring asks of a template, with python, java and rust templates.
"""

import importlib.util
import io
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fake_github import digest
from tests.test_alerting import apps_routes_apps

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).resolve().parent / "fake_github.py"
# Not the real org: new-app.py takes it from the platform.yaml the world writes (PT-279).
ORG = "fake-org"
PREFIX = "fake-prefix"  # platform.yaml's prefix in the fake platform (PT-278)
TEMPLATE = f"{ORG}/app-template"
LANGS = ("python", "java", "rust")
# What new-app.py and check-apps.py read from the platform checkout they run in.
PLATFORM_FILES = [
    "platform.yaml",
    "scripts/new-app.py",
    "scripts/check-apps.py",
    "scripts/lib/github_raw.py",
    "scripts/gen_slo_rules.py",
    "scripts/load-app-env.sh",
    "scripts/lib/app-env.sh",
    "scripts/lib/platform.sh",
    "deploy/secrets/app-stores.yaml",
    "deploy/argocd/platform/values.yaml",
    "deploy/kind/monitoring-values.yaml",
    "apps/unrouted-apps.yaml",
    *(str(p.relative_to(ROOT)) for p in sorted((ROOT / "deploy/kind/tools").glob("*.yaml"))),
]
CHART_TAGS = ("service/v1.7.0", "service/v1.7.1")  # the platform's chart releases
# Git without the developer's config (signing, hooks, default branch).
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}
SLOS = """window: 30d
runbook_url: https://github.com/{repo}/blob/main/README.md#slo-burn-rate-alerts
slos:
  - name: {app}-availability
    description: The app answers without a server error
    objective: 0.995
    sli:
      type: availability
      selector: 'job="{app}", route!~"/healthz|/readyz|unmatched"'
"""
ENV = """environment: {env}
image:
  digest: "" # no release deployed yet
gateway:
  hostnames: ["{host}"]
"""
# Each language's build files, which name the template only as text.
BUILD = {
    "python": {"pyproject.toml": 'name = "{app}"\n', "uv.lock": 'name = "{app}"\n'},
    "java": {"pom.xml": "<artifactId>{app}</artifactId>\n"},
    "rust": {"Cargo.toml": 'name = "{app}"\n', "Cargo.lock": 'name = "{app}"\n'},
}


# What create keeps of the template's CI jobs, and its Dependabot entry, per --lang.
KEPT = {
    "python": (["check", "image"], "uv"),
    "java": (["java-check"], "maven"),
    "rust": (["rust-check", "rust-image"], "cargo"),
}
# app-template's CI and Dependabot, trimmed: each template's jobs and entries name its folder.
CI = """name: CI
on: [pull_request]
jobs:
  scope:
    runs-on: ubuntu-latest
    steps:
      - run: scripts/ci-scope.sh
  check:
    needs: scope
    uses: ./.github/workflows/check.yml
    with:
      working-directory: apps/python-template
  image:
    needs: scope
    uses: ./.github/workflows/image.yml
    with:
      context: apps/python-template
  # The java template's.
  java-check:
    needs: scope
    uses: ./.github/workflows/check.yml
    with:
      working-directory: apps/java-template
  rust-check:
    needs: scope
    uses: ./.github/workflows/check.yml
    with:
      working-directory: apps/rust-template
  rust-image:
    needs: scope
    uses: ./.github/workflows/image.yml
    with:
      context: apps/rust-template
  deploy:
    needs: scope
    runs-on: ubuntu-latest
    steps:
      - run: ls apps
  gate:
    name: ci
    needs: [scope, check, image, java-check, rust-check, rust-image, deploy]
    runs-on: ubuntu-latest
    steps:
      - run: "true"
"""
DEPENDABOT = """version: 2
updates:
  - package-ecosystem: uv
    directories: [/apps/python-template]
  # Spring Boot's parent pins most versions.
  - package-ecosystem: maven
    directories: [/apps/java-template]
  - package-ecosystem: cargo
    directories: [/apps/rust-template]
  - package-ecosystem: docker
    directories: [/apps/*]
"""


def _template(platform_sha: str) -> dict[str, str]:
    """The template repo's files."""
    files = {
        "platform.lock": f"{ORG}/platform@{platform_sha}\n",
        "README.md": f"# {TEMPLATE}\n",
        ".github/workflows/ci.yml": CI,
        ".github/dependabot.yaml": DEPENDABOT,
    }
    for lang in LANGS:
        app = f"{lang}-template"
        d = f"apps/{app}"
        files |= {
            f"{d}/deploy/service/values.yaml": f"image:\n  repository: ghcr.io/{TEMPLATE}/{app}\n",
            f"{d}/deploy/service/slo-rules.values.yaml": "# stale: create regenerates it\n",
            f"{d}/deploy/prometheus/slos.yaml": SLOS.format(repo=TEMPLATE, app=app),
            f"{d}/deploy/envs/staging.yaml": ENV.format(
                env="staging", host=f"staging.{app}.localhost"
            ),
            f"{d}/deploy/envs/prod.yaml": ENV.format(env="prod", host=f"{app}.localhost"),
        }
        files |= {f"{d}/{name}": text.format(app=app) for name, text in BUILD[lang].items()}
    return files


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        text=True,
        capture_output=True,
        env=os.environ | GIT_ENV,
    ).stdout


def _commit(work: Path, files: dict[str, str], bare: Path) -> str:
    """A repo of files at work, pushed to a new bare repo; its commit."""
    for name, text in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(text)
    _git("init", "-q", "-b", "main", cwd=work)
    _git("add", "-A", cwd=work)
    _git("commit", "-qm", "init", cwd=work)
    _git("init", "-q", "--bare", "-b", "main", str(bare), cwd=work)
    _git("remote", "add", "origin", str(bare), cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    return _git("rev-parse", "HEAD", cwd=work).strip()


@dataclass
class World:
    """A fake GitHub, a platform checkout, and the folder new-app.py runs from."""

    root: Path
    env: dict[str, str]

    @property
    def platform(self) -> Path:
        return self.root / "platform"

    @property
    def work(self) -> Path:
        return self.root / "work"

    def bare(self, repo: str) -> Path:
        return self.root / "gh/remotes" / f"{repo}.git"

    def new_app(
        self, *args: str, ok: bool = True, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        script = self.platform / "scripts/new-app.py"
        result = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=self.work,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        assert (result.returncode == 0) is ok, result.stderr
        return result

    def show(self, repo: str, ref: str, path: str) -> str:
        """A file in a repo of the fake GitHub, at a ref."""
        return _git("show", f"{ref}:{path}", cwd=self.bare(repo))

    def files(self, repo: str, ref: str = "main") -> list[str]:
        return _git("ls-tree", "-r", "--name-only", ref, cwd=self.bare(repo)).split()

    def calls(self, *prefix: str) -> list[dict[str, Any]]:
        """The fake gh and uv calls whose command starts with prefix."""
        lines = (self.root / "gh/calls.jsonl").read_text().splitlines()
        calls = [json.loads(line) for line in lines]
        return [c for c in calls if c["cmd"][: len(prefix)] == list(prefix)]


@pytest.fixture
def world(tmp_path: Path) -> World:
    """The platform's repo (PLATFORM_FILES, no apps yet, and CHART_TAGS) and the template's."""
    gh = tmp_path / "gh"
    bin_dir = tmp_path / "bin"
    for d in (gh, bin_dir, tmp_path / "work"):
        d.mkdir()
    for tool in ("gh", "uv", "kubectl"):
        (bin_dir / tool).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" {tool} "$@"\n')
        (bin_dir / tool).chmod(0o755)
    env = os.environ | GIT_ENV | {"FAKE_GH_DIR": str(gh), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    env["KEYCHAIN"] = "0"  # load-app-env.sh and new-app.py leave the developer's Keychain alone
    env.pop("SLACK_BOT_TOKEN", None)  # no Slack unless a test's fake (the slack fixture)
    w = World(tmp_path, env)

    files = {f: (ROOT / f).read_text() for f in PLATFORM_FILES}
    # The real file's header, and no app's probes yet: this platform runs no app.
    probes = (ROOT / "apps/front-door-probes.yaml").read_text()
    files["apps/front-door-probes.yaml"] = re.sub(
        r"(?ms)^appFrontDoorProbes:\n.*", "appFrontDoorProbes: []\n", probes
    )
    # servicemonitor's probe is with the tools' (it is on their listener): it goes too.
    tools = files["deploy/argocd/platform/values.yaml"]
    files["deploy/argocd/platform/values.yaml"] = re.sub(r".*# servicemonitor-.*\n", "", tools)
    config = (ROOT / "platform.yaml").read_text()
    config = re.sub(r"(?m)^(  org:) .*", rf"\1 {ORG}", config)
    files["platform.yaml"] = re.sub(r"(?m)^prefix: .*", f"prefix: {PREFIX}", config)
    sha = _commit(w.platform, files, w.bare(f"{ORG}/platform"))
    for tag in CHART_TAGS:
        _git("tag", tag, cwd=w.platform)
    _git("push", "-q", "origin", "--tags", cwd=w.platform)
    _git("fetch", "-q", "origin", cwd=w.platform)

    _commit(tmp_path / "template", _template(sha), w.bare(TEMPLATE))
    return w


@pytest.mark.parametrize("lang", LANGS)
def test_create_keeps_one_template_and_renames_it(world: World, lang: str) -> None:
    world.new_app("create", "shop", "--lang", lang)
    repo = f"{ORG}/shop"
    files = world.files(repo)
    assert {f.split("/")[1] for f in files if f.startswith("apps/")} == {"shop"}
    assert "apps/shop/deploy/envs/staging.yaml" in files
    # No name of the template repo or of any template is left, in any file.
    for name in ("app-template", *(f"{lang}-template" for lang in LANGS)):
        grep = subprocess.run(
            ["git", "grep", "-l", "-e", name, "main"], cwd=world.bare(repo), capture_output=True
        )
        assert grep.returncode == 1, f"{name} left in {grep.stdout!r}"
    values = yaml.safe_load(world.show(repo, "main", "apps/shop/deploy/service/values.yaml"))
    assert values["image"]["repository"] == f"ghcr.io/{repo}/shop"
    staging = yaml.safe_load(world.show(repo, "main", "apps/shop/deploy/envs/staging.yaml"))
    assert staging["gateway"]["hostnames"] == ["staging.shop.localhost"]
    for name in BUILD[lang]:
        assert "shop" in world.show(repo, "main", f"apps/shop/{name}")


@pytest.mark.parametrize("lang", LANGS)
def test_create_drops_the_other_templates_ci_jobs_and_dependabot_entries(
    world: World, lang: str
) -> None:
    world.new_app("create", "shop", "--lang", lang)
    jobs, ecosystem = KEPT[lang]
    ci = yaml.safe_load(world.show(f"{ORG}/shop", "main", ".github/workflows/ci.yml"))
    assert list(ci["jobs"]) == ["scope", *jobs, "deploy", "gate"]
    assert ci["jobs"]["gate"]["needs"] == ["scope", *jobs, "deploy"]
    bot = yaml.safe_load(world.show(f"{ORG}/shop", "main", ".github/dependabot.yaml"))
    assert [(u["package-ecosystem"], u["directories"]) for u in bot["updates"]] == [
        (ecosystem, ["/apps/shop"]),
        ("docker", ["/apps/*"]),
    ]


@pytest.mark.parametrize("lang", LANGS)
def test_create_regenerates_the_slo_rules_and_the_lockfile(world: World, lang: str) -> None:
    world.new_app("create", "shop", "--lang", lang)
    rules = world.show(f"{ORG}/shop", "main", "apps/shop/deploy/service/slo-rules.values.yaml")
    assert "name: slo-shop-availability" in rules
    # What the generator at platform.lock's commit writes: its own --check agrees.
    subprocess.run(
        [sys.executable, str(world.platform / "scripts/gen_slo_rules.py"), "--check",
         "--spec", "deploy/prometheus/slos.yaml",
         "--values", "--out", "deploy/service/slo-rules.values.yaml"],
        cwd=world.work / "shop/apps/shop", check=True, capture_output=True,
    )  # fmt: skip
    lock = world.calls("uv", "lock")
    assert [Path(c["cwd"]).name for c in lock] == (["shop"] if lang == "python" else [])


def test_create_sets_up_the_repo_and_tags_the_first_release(world: World) -> None:
    world.new_app("create", "shop", "--lang", "python")
    repo = f"{ORG}/shop"
    [create] = world.calls("gh", "repo", "create")
    assert create["cmd"][4:] == ["--public", "--template", TEMPLATE, "--clone"]
    [edit] = world.calls("gh", "repo", "edit", repo)
    assert {"--enable-squash-merge", "--enable-auto-merge", "--delete-branch-on-merge"} <= set(
        edit["cmd"]
    )
    [ruleset] = world.calls("gh", "api", "-X", "POST", f"repos/{repo}/rulesets")
    rules = json.loads(ruleset["stdin"])["rules"]
    assert rules[0]["parameters"]["required_status_checks"] == [{"context": "ci"}]
    assert _git("tag", cwd=world.bare(repo)).split() == ["shop/v0.1.0"]


def test_create_team_grants_the_team_push_on_the_new_repo(world: World) -> None:
    """PT-282: the app's team can push to its repo; the team is checked before the repo exists."""
    result = world.new_app("create", "shop", "--lang", "python", "--team", "payments")
    [check] = world.calls("gh", "api", f"orgs/{ORG}/teams/payments")
    [grant] = world.calls("gh", "api", "-X", "PUT", f"orgs/{ORG}/teams/payments/repos/{ORG}/shop")
    assert grant["cmd"][5:] == ["-f", "permission=push"]
    calls = [c["cmd"] for c in world.calls("gh")]
    assert calls.index(check["cmd"]) < calls.index(world.calls("gh", "repo", "create")[0]["cmd"])
    assert "payments can push to" in result.stdout


def test_create_without_team_prints_the_command_to_grant_one(world: World) -> None:
    result = world.new_app("create", "shop", "--lang", "python")
    assert not world.calls("gh", "api", "-X", "PUT")
    want = f"gh api -X PUT orgs/{ORG}/teams/<team>/repos/{ORG}/shop -f permission=push"
    assert want in result.stdout


def _check_apps(world: World, branch: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """scripts/check-apps.py, as the platform's branch has it, on that branch, with helm and
    GitHub's raw files faked: the chart releases are CHART_TAGS, and render the HTTPRoute of
    the layered values' gateway.hostnames; an app's values files come from its fake repo."""
    checkout = world.root / f"checkout-{branch}"
    platform = world.bare(f"{ORG}/platform")
    _git("clone", "-q", "-b", branch, str(platform), str(checkout), cwd=world.root)
    # The routes are the real ones, so the apps they already name exist (PT-355), with no env
    # file: this check is about the new app's.
    for app in apps_routes_apps((ROOT / "deploy/kind/monitoring-values.yaml").read_text()):
        (checkout / "apps" / app / "envs").mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("check_apps", checkout / "scripts/check-apps.py")
    assert spec
    assert spec.loader
    check_apps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_apps)
    charts = {digest(t): t.removeprefix("service/v") for t in CHART_TAGS}

    def helm(*cmd: str) -> str:
        chart = next(a for a in cmd if a.startswith("oci://")).split("@")[1]
        if chart not in charts:
            raise subprocess.CalledProcessError(1, cmd, stderr="not found")
        if cmd[1] == "show":
            return yaml.safe_dump({"version": charts[chart]})
        values: dict[str, Any] = {}
        for flag, path in itertools.pairwise(cmd):
            if flag == "--values":
                values |= yaml.safe_load(Path(path).read_text())
        route = {
            "parentRefs": [{"name": "front-door"}],
            "hostnames": values["gateway"]["hostnames"],
        }
        return yaml.safe_dump({"kind": "HTTPRoute", "metadata": {"name": cmd[2]}, "spec": route})

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        raw = url.removeprefix("https://raw.githubusercontent.com/")
        owner, repo, revision, path = raw.split("/", 3)
        return io.BytesIO(world.show(f"{owner}/{repo}", revision, path).encode())

    monkeypatch.setattr(check_apps, "run", helm)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(sys, "argv", ["check-apps.py", "--out", str(world.root / "renders")])
    assert check_apps.main() == 0, check_apps.errors


def _platform_pr(world: World, env: str) -> dict[str, Any]:
    """The platform PR that adds the app's env."""
    prs = json.loads((world.root / "gh/prs.json").read_text())
    [pr] = [p for p in prs if p["repo"] == f"{ORG}/platform" and p["head"] == f"apps-shop-{env}"]
    return dict(pr)


def test_staging_deploys_the_release_and_registers_the_app(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.new_app("create", "shop", "--lang", "python")
    world.new_app("staging", "shop")
    # The app's staging runs its first release: the deploy PR merged.
    app_env = world.show(f"{ORG}/shop", "main", "apps/shop/deploy/envs/staging.yaml")
    assert yaml.safe_load(app_env)["image"]["digest"] == digest("shop/v0.1.0")

    branch = "apps-shop-staging"
    env = yaml.safe_load(world.show(f"{ORG}/platform", branch, "apps/shop/envs/staging.yaml"))
    assert env == {
        "app": "shop",
        "env": "staging",
        "chart": {"version": "1.7.1", "digest": digest("service/v1.7.1")},  # the latest
        "values": {
            "repoURL": f"https://github.com/{ORG}/shop.git",
            "revision": "main",
            "files": ["apps/shop/deploy/service/values.yaml", "apps/shop/deploy/envs/staging.yaml"],
        },
    }
    project = yaml.safe_load(world.show(f"{ORG}/platform", branch, "apps/shop/project.yaml"))
    assert [d["namespace"] for d in project["spec"]["destinations"]] == ["shop-staging"]
    probes = yaml.safe_load(world.show(f"{ORG}/platform", branch, "apps/front-door-probes.yaml"))
    assert probes["appFrontDoorProbes"] == [
        {"hostname": "staging.shop.localhost", "listener": "http", "path": "/healthz"}
    ]
    assert _platform_pr(world, "staging")["merged"]  # auto-merge
    _check_apps(world, branch, monkeypatch)


def _store(world: World, ref: str, app: str) -> dict[str, Any]:
    """The app's own store in the platform's app-stores.yaml at ref, by kind."""
    docs = yaml.safe_load_all(world.show(f"{ORG}/platform", ref, "deploy/secrets/app-stores.yaml"))
    return {d["kind"]: d for d in docs if d["metadata"]["name"] in (app, f"{app}-reader")}


def test_staging_adds_the_apps_store_and_says_how_to_load_its_keys(world: World) -> None:
    world.new_app("create", "shop", "--lang", "python")
    result = world.new_app("staging", "shop")
    store = _store(world, "main", "shop")  # the platform PR merged
    assert sorted(store) == ["ClusterSecretStore", "Role", "RoleBinding", "ServiceAccount"]
    assert store["Role"]["rules"][0]["resourceNames"] == ["shop"]
    selector = store["ClusterSecretStore"]["spec"]["conditions"][0]["namespaceSelector"]
    assert selector == {"matchLabels": {"easypeasyops.github.io/app": "shop"}}
    assert _store(world, "main", "deploybot")  # the other apps' stay
    assert "scripts/load-app-env.sh shop <dotenv file>" in result.stdout.splitlines()[-1]
    # Its alerts reach Slack only once its channels exist and it is listed (PT-235).
    assert "create #shop-alerts-staging and #shop-alerts-prod, then add shop" in result.stdout
    assert not world.calls("kubectl")
    world.new_app("prod", "shop")
    docs = world.show(f"{ORG}/platform", "apps-shop-prod", "deploy/secrets/app-stores.yaml")
    assert docs.count("name: shop-reader\n") == 3  # still one store: its SA, Role, binding


@pytest.fixture
def slack(world: World) -> Iterator[list[dict[str, Any]]]:
    """A fake Slack API for new-app.py: each request's path, token and JSON body or query.
    It has #shop-alerts-prod already (name_taken), on the second page of conversations.list;
    a channel name in $FAKE_SLACK_REFUSE gets missing_scope, one in $FAKE_SLACK_HIDDEN is
    left out of the list (archived or private), and a member ID in $FAKE_SLACK_ALREADY_IN gets
    already_in_channel."""
    requests: list[dict[str, Any]] = []
    pages: dict[str, dict[str, Any]] = {
        "": {"channels": [{"id": "C-general", "name": "general"}], "next_cursor": "page2"},
        "page2": {"channels": [{"id": "C-shop-alerts-prod", "name": "shop-alerts-prod"}]},
    }

    class Slack(BaseHTTPRequestHandler):
        def answer(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
            log = world.root / "gh/calls.jsonl"  # what the fake gh had been asked so far
            seen = [json.loads(line)["cmd"] for line in log.read_text().splitlines()]
            runs = sum(1 for c in seen if c[:3] == ["gh", "run", "list"])
            requests.append(
                {"path": path, "auth": self.headers["Authorization"], "run_lists": runs, **body}
            )
            if path == "/conversations.list":
                page = pages[body.get("cursor", "")]
                meta = {"next_cursor": page.get("next_cursor", "")}
                hidden = world.env.get("FAKE_SLACK_HIDDEN")
                channels = [c for c in page["channels"] if c["name"] != hidden]
                return {"ok": True, "channels": channels, "response_metadata": meta}
            if path == "/conversations.invite":
                if body["users"] == world.env.get("FAKE_SLACK_ALREADY_IN"):
                    return {"ok": False, "error": "already_in_channel"}
                return {"ok": True}
            if body["name"] == world.env.get("FAKE_SLACK_REFUSE"):
                return {"ok": False, "error": "missing_scope"}
            if body["name"] == "shop-alerts-prod":
                return {"ok": False, "error": "name_taken"}
            return {"ok": True, "channel": {"id": f"C-{body['name']}", "name": body["name"]}}

        def reply(self, answer: dict[str, Any]) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.reply(self.answer(self.path, body))

        def do_GET(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            self.reply(self.answer(url.path, dict(urllib.parse.parse_qsl(url.query))))

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Slack)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    world.env["SLACK_API"] = f"http://127.0.0.1:{server.server_port}"
    world.env["SLACK_BOT_TOKEN"] = "xoxb-fake"  # noqa: S105 # the fake's
    yield requests
    server.shutdown()
    server.server_close()


def _invites(slack: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(r["channel"], r["users"]) for r in slack if r["path"] == "/conversations.invite"]


EMRAH = "U0CGNQPSLKA"  # platform.yaml's slack.invite, the platform's list


def test_staging_creates_the_alert_channels_and_routes_the_app_to_them(
    world: World, slack: list[dict[str, Any]]
) -> None:
    """PT-259: with the bot's token, the channels are made (an existing one kept) and the
    platform PR lists the app in the three `apps` routes, so its alerts reach Slack."""
    world.new_app("create", "shop", "--lang", "python")
    result = world.new_app("staging", "shop")
    assert [(r["path"], r.get("name")) for r in slack if "list" not in r["path"]] == [
        ("/conversations.create", "shop-alerts-staging"),
        ("/conversations.invite", None),
        ("/conversations.create", "shop-alerts-prod"),
        ("/conversations.invite", None),
    ]
    assert {r["auth"] for r in slack} == {"Bearer xoxb-fake"}
    assert "#shop-alerts-staging: created" in result.stdout
    assert "#shop-alerts-prod: already there" in result.stdout
    values = world.show(
        f"{ORG}/platform", "apps-shop-staging", "deploy/kind/monitoring-values.yaml"
    )
    assert "shop" in apps_routes_apps(values)  # all three, sorted
    assert "`apps` routes" in _platform_pr(world, "staging")["body"]
    assert "then add shop" not in result.stdout
    unrouted = world.show(f"{ORG}/platform", "apps-shop-staging", "apps/unrouted-apps.yaml")
    assert "shop" not in (yaml.safe_load(unrouted)["unroutedApps"] or {})


def test_staging_waits_for_a_release_run_github_has_not_registered_yet(
    world: World, slack: list[dict[str, Any]]
) -> None:
    """PT-291: create pushes the tag and the e2e runs staging ~1 s later, before GitHub lists
    the release run. staging polls for it, and does so before it touches Slack."""
    world.new_app("create", "shop", "--lang", "python")
    world.env["FAKE_GH_RUN_LATE"] = "1"  # the first `gh run list` answers []
    world.new_app("staging", "shop")  # one 5 s poll
    lists = world.calls("gh", "run", "list")
    assert len([c for c in lists if "--event" not in c["cmd"]]) == 2  # the release's
    assert slack
    assert {r["run_lists"] for r in slack} == {2}  # found before the first Slack request
    assert _platform_pr(world, "staging")


def test_staging_invites_the_platforms_list_and_the_apps_into_both_channels(
    world: World, slack: list[dict[str, Any]]
) -> None:
    """PT-270: the platform's list and the app's apps/<app>/deploy/alerts.yaml, merged, into
    each channel: a new one by the ID create gives, an existing one by its name's ID."""
    world.new_app("create", "shop", "--lang", "python")
    alerts = world.work / "shop/apps/shop/deploy/alerts.yaml"
    alerts.write_text(f"slack:\n  invite: [U0TEAM1, {EMRAH}, U0TEAM2]\n")  # Emrah once
    result = world.new_app("staging", "shop")
    people = [EMRAH, "U0TEAM1", "U0TEAM2"]
    assert _invites(slack) == [
        *(("C-shop-alerts-staging", p) for p in people),
        *(("C-shop-alerts-prod", p) for p in people),  # found on list's second page
    ]
    assert [r.get("cursor") for r in slack if r["path"] == "/conversations.list"] == [
        None,
        "page2",
    ]
    assert f"#shop-alerts-prod: {EMRAH} invited" in result.stdout


def test_staging_without_the_apps_list_invites_the_platforms_and_already_in_is_fine(
    world: World, slack: list[dict[str, Any]]
) -> None:
    """No apps/<app>/deploy/alerts.yaml is an empty list; already_in_channel is success, so a
    rerun goes through."""
    world.new_app("create", "shop", "--lang", "python")
    world.env["FAKE_SLACK_ALREADY_IN"] = EMRAH
    result = world.new_app("staging", "shop")
    assert _invites(slack) == [("C-shop-alerts-staging", EMRAH), ("C-shop-alerts-prod", EMRAH)]
    assert f"#shop-alerts-staging: {EMRAH} already in" in result.stdout


def test_a_taken_name_slack_lists_no_public_channel_for_stops_staging(
    world: World, slack: list[dict[str, Any]]
) -> None:
    """name_taken, but conversations.list has no such public, unarchived channel: archived or
    private, so the routes would fail every send, and there is nothing to invite into."""
    world.new_app("create", "shop", "--lang", "python")
    world.env["FAKE_SLACK_HIDDEN"] = "shop-alerts-prod"
    result = world.new_app("staging", "shop", ok=False)
    assert "Slack has #shop-alerts-prod, but archived or private" in result.stderr
    assert not world.calls("gh", "pr", "create")


def test_a_slack_refusal_stops_staging_before_anything_else(
    world: World, slack: list[dict[str, Any]]
) -> None:
    world.new_app("create", "shop", "--lang", "python")
    world.env["FAKE_SLACK_REFUSE"] = "shop-alerts-staging"
    result = world.new_app("staging", "shop", ok=False)
    assert "Slack refused #shop-alerts-staging: missing_scope" in result.stderr
    assert not world.calls("gh", "pr", "create")  # no digest PR, no platform PR


def test_staging_without_a_slack_token_leaves_the_routes_and_says_what_to_do(
    world: World,
) -> None:
    world.new_app("create", "shop", "--lang", "python")
    result = world.new_app("staging", "shop")
    values = world.show(
        f"{ORG}/platform", "apps-shop-staging", "deploy/kind/monitoring-values.yaml"
    )
    assert "shop" not in apps_routes_apps(values)
    assert "create #shop-alerts-staging and #shop-alerts-prod, then add shop" in result.stdout
    unrouted = world.show(f"{ORG}/platform", "apps-shop-staging", "apps/unrouted-apps.yaml")
    assert "shop" in yaml.safe_load(unrouted)["unroutedApps"]  # PT-298: check-apps step 8
    assert "`apps/unrouted-apps.yaml`" in _platform_pr(world, "staging")["body"]


def test_env_file_loads_the_keys_once_the_store_has_merged(world: World) -> None:
    world.new_app("create", "shop", "--lang", "python")
    keys = world.root / "shop.env"
    keys.write_text("# shop's keys\nAPI_KEY=hunter2\n\nTOKEN=s3cret\n")
    result = world.new_app("staging", "shop", "--env-file", str(keys))
    assert "secret-store/shop holds: API_KEY TOKEN" in result.stdout
    [create] = world.calls("kubectl", "-n", "secret-store", "create")
    assert f"--from-env-file={keys}" in create["cmd"]
    # It loaded once the platform PR, which adds the store, had merged.
    calls = (world.root / "gh/calls.jsonl").read_text().splitlines()
    merged = max(i for i, c in enumerate(calls) if '"pr", "view"' in c and "platform" in c)
    assert merged < next(i for i, c in enumerate(calls) if '"kubectl"' in c)
    assert "hunter2" not in "".join(calls)  # values never reach an argument or output
    assert "hunter2" not in result.stdout + result.stderr


def test_env_file_must_exist(world: World) -> None:
    assert "no such file" in world.new_app("staging", "shop", "--env-file", "nope", ok=False).stderr


def test_prod_promotes_staging_and_leaves_the_merge_to_emrah(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.new_app("create", "shop", "--lang", "python")
    world.new_app("staging", "shop")
    world.new_app("prod", "shop")
    app_env = world.show(f"{ORG}/shop", "main", "apps/shop/deploy/envs/prod.yaml")
    assert yaml.safe_load(app_env)["image"]["digest"] == digest("shop/v0.1.0")

    branch = "apps-shop-prod"
    env = yaml.safe_load(world.show(f"{ORG}/platform", branch, "apps/shop/envs/prod.yaml"))
    assert env["chart"] == {"version": "1.7.1", "digest": digest("service/v1.7.1")}  # staging's
    assert env["values"]["files"] == [
        "apps/shop/deploy/service/values.yaml",
        "apps/shop/deploy/service/slo-rules.values.yaml",  # prod ships the SLO rules
        "apps/shop/deploy/envs/prod.yaml",
    ]
    project = yaml.safe_load(world.show(f"{ORG}/platform", branch, "apps/shop/project.yaml"))
    namespaces = [d["namespace"] for d in project["spec"]["destinations"]]
    assert namespaces == ["shop-staging", "shop-prod"]
    probes = yaml.safe_load(world.show(f"{ORG}/platform", branch, "apps/front-door-probes.yaml"))
    hostnames = [p["hostname"] for p in probes["appFrontDoorProbes"]]
    assert hostnames == ["staging.shop.localhost", "shop.localhost"]
    pr = _platform_pr(world, "prod")
    assert not pr["merged"]
    assert "Emrah merges it" in pr["body"]
    assert not world.calls("gh", "pr", "merge", pr["url"])
    _check_apps(world, branch, monkeypatch)


def test_repo_names_the_apps_repo_in_every_step(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = world.new_app("create", "shop", "--lang", "rust", "--repo", "shop-repo")
    assert "Next: new-app.py staging shop --repo shop-repo" in result.stdout
    repo = f"{ORG}/shop-repo"
    assert (world.work / "shop-repo/apps/shop").is_dir()
    values = yaml.safe_load(world.show(repo, "main", "apps/shop/deploy/service/values.yaml"))
    assert values["image"]["repository"] == f"ghcr.io/{repo}/shop"
    world.new_app("staging", "shop", "--repo", "shop-repo")
    env = yaml.safe_load(
        world.show(f"{ORG}/platform", "apps-shop-staging", "apps/shop/envs/staging.yaml")
    )
    assert env["values"]["repoURL"] == f"https://github.com/{repo}.git"
    project = yaml.safe_load(
        world.show(f"{ORG}/platform", "apps-shop-staging", "apps/shop/project.yaml")
    )
    assert f"https://github.com/{repo}.git" in project["spec"]["sourceRepos"]
    _check_apps(world, "apps-shop-staging", monkeypatch)


def test_dir_and_version_name_the_checkout_and_the_first_release(world: World) -> None:
    (world.work / "checkouts").mkdir()
    checkout = "checkouts/shop-app"
    world.new_app("create", "shop", "--lang", "java", "--dir", checkout, "--version", "1.2.0")
    assert (world.work / checkout / "apps/shop").is_dir()
    assert _git("tag", cwd=world.bare(f"{ORG}/shop")).split() == ["shop/v1.2.0"]
    world.new_app("staging", "shop", "--dir", checkout)
    app_env = world.show(f"{ORG}/shop", "main", "apps/shop/deploy/envs/staging.yaml")
    assert yaml.safe_load(app_env)["image"]["digest"] == digest("shop/v1.2.0")


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["create", "Shop", "--lang", "python"], "an app name is lowercase letters"),
        (["create", "shop"], "create needs --lang"),
        (["staging", "shop", "--team", "payments"], "--team is for create"),
        (["create", "shop", "--lang", "python", "--team", "Pay ments"], "a team slug is"),
        (
            ["create", "shop", "--lang", "go"],
            f"{TEMPLATE} has no apps/go-template/, only: "
            "java-template, python-template, rust-template",
        ),
    ],
)
def test_create_refuses(world: World, args: list[str], error: str) -> None:
    assert error in world.new_app(*args, ok=False).stderr


def test_local_changes_nothing_on_github(world: World) -> None:
    """create and staging --local: the template cloned, the platform side in the checkout,
    the keys loaded; no repo, push, tag, release wait or PR (PT-209's nightly)."""
    _git("switch", "-q", "-c", "broken", cwd=world.root / "template")
    _git("commit", "-q", "--allow-empty", "-m", "broken", cwd=world.root / "template")
    _git("push", "-q", "origin", "broken", cwd=world.root / "template")
    world.new_app(
        "create", "shop", "--lang", "python", "--local", "--template-ref", "broken", "--team", "t"
    )
    checkout = world.work / "shop"
    assert _git("log", "-1", "--format=%s", "HEAD~", cwd=checkout).strip() == "broken"
    assert (checkout / "apps/shop/deploy/envs/staging.yaml").is_file()
    keys = world.root / "shop.env"
    keys.write_text("API_KEY=hunter2\n")
    result = world.new_app("staging", "shop", "--local", "--env-file", str(keys))
    assert "secret-store/shop holds: API_KEY" in result.stdout

    env = yaml.safe_load((world.platform / "apps/shop/envs/staging.yaml").read_text())
    assert env["chart"] == {"version": "1.7.1", "digest": digest("service/v1.7.1")}
    project = (world.platform / "apps/shop/project.yaml").read_text()
    assert f"oci://ghcr.io/{ORG}/charts/service" in project
    assert f"https://github.com/{ORG}/platform.git" in project
    real = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]["org"]
    shown = result.stdout + result.stderr + project
    assert not re.search(rf"(github\.com|ghcr\.io)/{real}\b|\b{real}/", shown)  # PT-279
    ours = yaml.safe_load((ROOT / "platform.yaml").read_text())["prefix"]
    assert f"{ours}-" not in shown  # PT-278
    assert f"com.{ours}." not in shown
    assert "staging.shop.localhost" in (world.platform / "apps/front-door-probes.yaml").read_text()
    assert "name: shop-reader" in (world.platform / "deploy/secrets/app-stores.yaml").read_text()
    assert not world.bare(f"{ORG}/shop").exists()
    assert json.loads((world.root / "gh/prs.json").read_text()) == []
    assert not world.calls("gh", "repo", "create")
    assert not world.calls("gh", "run")  # no release waited for
    assert not world.calls("gh", "api")  # no team checked or granted (PT-282)
    assert _git("branch", "--list", "apps-*", cwd=world.platform) == ""


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["create", "shop", "--lang", "python", "--template-ref", "x"], "create --local"),
        (["staging", "shop", "--local", "--template-ref", "x"], "create --local"),
        (["prod", "shop", "--local"], "create and staging"),
    ],
)
def test_local_refuses(world: World, args: list[str], error: str) -> None:
    assert error in world.new_app(*args, ok=False).stderr


def test_no_merge_opens_the_platform_pr_and_leaves_it_unmerged(world: World) -> None:
    """PT-291: staging --no-merge opens the platform PR without merging it, and says so; the
    app's own digest PR still merges."""
    world.new_app("create", "shop", "--lang", "python")
    world.new_app("staging", "shop", "--no-merge")
    pr = _platform_pr(world, "staging")
    assert not pr["merged"]
    assert not world.calls("gh", "pr", "merge", pr["url"])
    assert "--no-merge" in pr["body"]
    app_env = world.show(f"{ORG}/shop", "main", "apps/shop/deploy/envs/staging.yaml")
    assert yaml.safe_load(app_env)["image"]["digest"] == digest("shop/v0.1.0")


def test_a_failed_check_stops_the_wait_and_names_the_check(world: World) -> None:
    """PT-291: the app's digest PR's ci fails, so auto-merge never fires. staging stops at once
    (the old wait polled 30 minutes; the timeout makes that a failure, not a hang) and says
    which check failed and where, before the onboarding run deletes the repo."""
    world.new_app("create", "shop", "--lang", "python")
    world.env["FAKE_GH_CHECK_FAILS"] = "ci"
    result = world.new_app("staging", "shop", ok=False, timeout=15)
    repo = f"{ORG}/shop"
    assert "won't merge: a CI run failed. OPEN, merge state BLOCKED, auto-merge on" in result.stderr
    assert f"  ci: failure https://github.com/{repo}/actions/runs/7" in result.stderr
    assert "  | ci\tBuild\terror: toomanyrequests: rate limit" in result.stderr
    assert "not merged after 30 minutes" not in result.stderr
    prs = json.loads((world.root / "gh/prs.json").read_text())
    assert [p["repo"] for p in prs] == [repo]  # the digest PR alone: no platform PR


def test_a_failed_runs_log_keeps_the_end_of_each_failed_job() -> None:
    """PT-396: `gh run view --log-failed` prints every failed job, `<job>\\t<step>\\t<line>`.
    The last 40 lines of it all were the last job's: on GKE runs 52376228060 and 52393472147
    that was `ci`, the summary, saying only `deploy: failure`. Each job keeps its own end,
    and `ci` goes when the job it sums up is there."""
    spec = importlib.util.spec_from_file_location("new_app", ROOT / "scripts/new-app.py")
    assert spec
    assert spec.loader
    new_app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(new_app)
    deploy = [f"deploy\tWait for staging\tline {n}" for n in range(45)]
    summary = [f"ci\tEvery job passed\tline {n}" for n in range(45)]
    kept = new_app.failed_job_ends("\n".join(deploy + summary) + "\n")
    assert kept == deploy[-40:]
    e2e = [f"e2e\tSmoke\tline {n}" for n in range(3)]
    assert new_app.failed_job_ends("\n".join(e2e + deploy)) == e2e + deploy[-40:]
    # `ci` alone is all there is to show.
    assert new_app.failed_job_ends("\n".join(summary)) == summary[-40:]
    assert new_app.failed_job_ends("") == []


@pytest.mark.parametrize(
    "args",
    [
        ["create", "shop", "--lang", "python", "--no-merge"],
        ["staging", "shop", "--local", "--no-merge"],
        ["staging", "shop", "--no-merge", "--env-file", "{keys}"],
        ["prod", "shop", "--no-merge"],
    ],
)
def test_no_merge_refuses_outside_staging(world: World, args: list[str]) -> None:
    keys = world.root / "shop.env"
    keys.write_text("API_KEY=hunter2\n")
    args = [a.replace("{keys}", str(keys)) for a in args]
    assert "--no-merge is for staging alone" in world.new_app(*args, ok=False).stderr
