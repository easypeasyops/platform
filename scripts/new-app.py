#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Take a new app from a template repo to prod, in three steps that each stop at a wait.

    uv run --script <platform>/scripts/new-app.py create  <app> --lang python [--team <team>]
    uv run --script <platform>/scripts/new-app.py staging <app> [--env-file <dotenv file>]
    uv run --script <platform>/scripts/new-app.py prod    <app>

Run it from the folder that holds your checkouts: the app's repo, <org>/<app>
(--repo names it otherwise; pass it to every step), is cloned to ./<repo> (--dir changes
that). The platform side is done in a throwaway worktree of this checkout, cut from
origin/main, so the checkout you run it from is left alone.

  create   creates the app's repo from the template repo and clones it. It keeps the one
           template --lang names, apps/<lang>-template: the others' folders go, and so
           do the CI jobs and Dependabot entries that name them. Then it renames
           <lang>-template to <app> and the template repo to <repo> (its URLs, the image's
           ghcr.io/<org>/<repo>/<app>), refreshes the lockfile, regenerates the SLO
           rules with gen_slo_rules.py at the app's platform.lock commit, and pushes. It
           sets the repo to squash-only with auto-merge, makes `ci` required on main, and
           tags <app>/v<version>, which releases the image. With --team, the org's team of
           that slug (checked before the repo is created) gets push on the repo; without,
           it prints the command that grants a team that (PT-282). Renovate needs no step: its
           app is installed on every repo in the org, and the template's renovate.json5
           configures it.
  staging  waits for the release and puts its image digest in the app's
           deploy/envs/staging.yaml (a PR that auto-merges). Then it opens the platform PR
           that adds apps/<app>/ with staging: the project, envs/staging.yaml at the latest
           service chart release, and the front-door probe, and the app's own store for its
           keys in deploy/secrets/app-stores.yaml. That PR auto-merges, and Argo CD
           deploys staging. Before all that, it creates the app's alert channels,
           #<app>-alerts-staging and #<app>-alerts-prod, with the Slack bot (Keychain's
           token; a public one that exists is kept) and invites the platform's list
           (platform.yaml's slack.invite) and the app's (apps/<app>/deploy/alerts.yaml in its
           checkout, if there is one) into both. The platform PR adds the app to
           Alertmanager's `apps` routes, so its alerts post there. Without a token it
           prints that step instead. With --env-file, it waits for that merge and loads the file's
           keys into the store (scripts/load-app-env.sh, which also saves them in Keychain);
           without, its last line is the load-app-env.sh command to run once it has merged.
           With --no-merge, the platform PR is opened without auto-merge: the weekly
           onboarding run (PT-291) waits for its `ci`, then closes it; a GKE or EKS run
           (PT-341) deploys the app from its branch, then closes it.
  prod     promotes the digest staging runs to deploy/envs/prod.yaml (a PR that
           auto-merges). Then it opens the platform PR that adds prod, at the chart version
           staging pins. That PR changes apps/<app>/envs/prod.yaml, so it doesn't
           auto-merge: the owner (platform.yaml) merges it.

With --local (create and staging), nothing on GitHub changes: the nightly's throwaway app
(PT-209) runs it so, as can anyone trying a template change. create clones the template
(at --template-ref, else its default branch) instead of creating a repo, and commits locally:
no push, no repo settings, no tag. staging skips the release and the digest PR (the image is
a local build), and writes the platform side into this checkout, uncommitted, instead of
opening a PR; --env-file loads the keys at once. check-apps.py doesn't run: it reads the
values files from the app's repo on GitHub, which doesn't exist.

What a template repo must have (app-template does; a new language's template, such as
go-template, joins it as apps/go-template/ and needs the same):
- apps/<lang>-template/ per template. Its name is its only placeholder.
- In .github/workflows/ci.yml, each template's jobs name its folder (`apps/<lang>-template`)
  and no other's, and the `ci` gate lists them in a one-line `needs: [...]`. The same in
  .github/dependabot.yaml, for its entries.
- Each template's deploy/ layout: service/values.yaml, service/slo-rules.values.yaml,
  prometheus/slos.yaml, and envs/staging.yaml and envs/prod.yaml, each with one
  `digest:` line (image.digest) and gateway.hostnames.
- A platform.lock.
- A release.yml that releases an <app>/vX.Y.Z tag and puts the image digest in its notes.
The lockfile refresh is the only step that depends on the language (LOCKFILES).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import yaml

PLATFORM = Path(__file__).resolve().parent.parent
GITHUB = yaml.safe_load((PLATFORM / "platform.yaml").read_text())["github"]  # PT-279
ORG = GITHUB["org"]
SLUG = f"{ORG}/{GITHUB['repo']}"  # this repo
PROBES = PLATFORM / "apps/front-door-probes.yaml"  # appFrontDoorProbes, the file's last key
STORES = PLATFORM / "deploy/secrets/app-stores.yaml"  # each app's own store for its keys
OWNER = yaml.safe_load((PLATFORM / "platform.yaml").read_text())["owner"]["name"]  # PT-277
# A lockfile in apps/<app>/ -> the command that refreshes it after the rename. Others, such
# as Cargo.lock, name the app only as text, and the rename already changed it.
LOCKFILES = {"uv.lock": ["uv", "lock"]}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ROUTES = PLATFORM / "deploy/kind/monitoring-values.yaml"  # Alertmanager's three `apps` routes
UNROUTED = PLATFORM / "apps/unrouted-apps.yaml"  # unroutedApps, the file's last key (PT-298)
APPS_LIST = re.compile(r'(=~ "\()([a-z0-9|-]+)(\)-\(prod\|staging\)")')  # their app lists
SLACK_API = os.environ.get("SLACK_API", "https://slack.com/api")  # the tests' is a fake
if not re.fullmatch(r"https://slack\.com/api|http://127\.0\.0\.1:\d+", SLACK_API):
    sys.exit(f"SLACK_API is Slack's or a local fake's, not {SLACK_API}: it gets the bot's token")
PREFIX = yaml.safe_load((PLATFORM / "platform.yaml").read_text())["prefix"]  # PT-278
SLACK_KEYCHAIN_SERVICE = f"{PREFIX}-slack-bot-token"  # scripts/lib/slack.sh's


def run(*cmd: str, cwd: Path | None = None) -> str:
    print("+", " ".join(cmd), file=sys.stderr)
    return subprocess.run(cmd, cwd=cwd, check=True, text=True, stdout=subprocess.PIPE).stdout


FAILED = {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}


def gh_json(*cmd: str) -> Any:
    return json.loads(subprocess.run(cmd, check=True, text=True, capture_output=True).stdout)


def failed_job_ends(log: str) -> list[str]:
    """The last 40 lines of each failed job in `gh run view --log-failed`'s output, whose
    lines start `<job>\\t`: the last 40 of it all are the last job's alone (PT-396). `ci`, the
    summary of the other jobs, is left out when one of them is there."""
    jobs: dict[str, list[str]] = {}
    for line in log.splitlines():
        jobs.setdefault(line.partition("\t")[0], []).append(line)
    if len(jobs) > 1:
        jobs.pop("ci", None)
    return [line for lines in jobs.values() for line in lines[-40:]]


def wait_merged(pr: str, repo: str) -> None:
    """Wait for an auto-merging PR. Its newest CI run failed (ci.yml's workflow, CI, holds the
    required `ci`: another workflow's failure doesn't block the merge), or auto-merge turned
    off, ends the wait at once. A PR that doesn't merge is reported with its runs (PT-291:
    the onboarding run deletes its app's repo, the only other record). The runs, not the
    PR's checks: a fine-grained token has Actions read but no Checks permission."""
    print(f"waiting for {pr} to merge", file=sys.stderr)
    view = ["gh", "pr", "view", pr, "-R", repo, "--json"]
    head = gh_json(*view, "headRefName")["headRefName"]
    runs_cmd = ["gh", "run", "list", "-R", repo, "--branch", head, "--event", "pull_request"]
    runs_cmd += ["--json", "databaseId,workflowName,name,status,conclusion,url"]
    for _ in range(90):  # 30 minutes; quietly, not a `run` line every 20 seconds
        p = gh_json(*view, "state,mergeStateStatus,autoMergeRequest")
        if p["state"] == "MERGED":
            return
        runs = gh_json(*runs_cmd)
        if p["state"] == "CLOSED" or not p["autoMergeRequest"]:
            why = f"{pr} won't merge"
            break
        ci = [r for r in runs if r["workflowName"] == "CI"]  # newest first
        if ci and ci[0]["conclusion"] in FAILED:
            why = f"{pr} won't merge: a CI run failed"
            break
        time.sleep(20)
    else:
        why = f"{pr} not merged after 30 minutes"
    auto = "on" if p["autoMergeRequest"] else "off"
    lines = [f"{why}. {p['state']}, merge state {p['mergeStateStatus']}, auto-merge {auto}"]
    lines += [f"  {r['name']}: {r['conclusion'] or r['status']} {r['url']}" for r in runs]
    if not runs:
        lines.append(f"  no CI run on {head}")
    for r in runs:  # the URLs die with an onboarding run's repo: keep each failed job's end
        if r["conclusion"] in FAILED:
            log = ["gh", "run", "view", str(r["databaseId"]), "-R", repo, "--log-failed"]
            out = subprocess.run(log, text=True, capture_output=True).stdout
            lines += [f"  | {line}" for line in failed_job_ends(out)]
    sys.exit("\n".join(lines))


def open_pr(repo: str, cwd: Path, branch: str, title: str, body: str, auto: bool) -> str:
    run("git", "push", "-u", "origin", branch, cwd=cwd)
    url = run(
        "gh",
        "pr",
        "create",
        "-R",
        repo,
        "--head",
        branch,
        "--title",
        title,
        "--body",
        body,
        cwd=cwd,
    ).strip()
    if auto:
        run("gh", "pr", "merge", url, "-R", repo, "--auto", "--squash", "--delete-branch")
    print(url)
    return url


def set_app_digest(app: str, repo: str, d: Path, env: str, digest: str, version: str) -> None:
    """Set image.digest in the app's deploy/envs/<env>.yaml with a PR; wait for its merge."""
    run("git", "fetch", "origin", cwd=d)
    branch = f"deploy-{env}-{version}"
    run("git", "switch", "-c", branch, "origin/main", cwd=d)
    f = d / f"apps/{app}/deploy/envs/{env}.yaml"
    text, n = re.subn(r"^(\s*digest:).*$", rf"\1 {digest}", f.read_text(), flags=re.M)
    if n != 1:
        sys.exit(f"{f}: expected one `digest:` line, found {n}")
    f.write_text(text)
    run("git", "commit", "-am", f"Deploy {app} {version} to {env}", cwd=d)
    pr = open_pr(
        repo,
        d,
        branch,
        f"Deploy {app} {version} to {env}",
        f"Sets `image.digest` in `apps/{app}/deploy/envs/{env}.yaml` to {app} "
        f"{version}'s image, `{digest}`.",
        auto=True,
    )
    wait_merged(pr, repo)
    run("git", "switch", "main", cwd=d)
    run("git", "pull", "--ff-only", cwd=d)


def project_yaml(app: str, repo: str, envs: list[str]) -> str:
    dests = "".join(
        f"    - {{ server: https://kubernetes.default.svc, namespace: {app}-{e} }}\n" for e in envs
    )
    nss = "".join(f'    - {{ group: "", kind: Namespace, name: {app}-{e} }}\n' for e in envs)
    return f"""# {app}'s Argo CD project. Least privilege, as every app's: the service chart, its
# repo, the platform's repo, and its own namespaces.

apiVersion: argoproj.io/v1alpha1
kind: AppProject
metadata:
  name: {app}
  namespace: argocd
spec:
  description: {app}'s environments (apps/{app}/envs)
  sourceRepos:
    - oci://ghcr.io/{ORG}/charts/service
    - https://github.com/{repo}.git
    - https://github.com/{SLUG}.git
  destinations:
{dests}  clusterResourceWhitelist: # by name: its own namespaces, no other
{nss}  namespaceResourceWhitelist:
    - {{ group: "*", kind: "*" }}
"""


def env_yaml(app: str, repo: str, env: str, version: str, digest: str) -> str:
    slo = f"    - apps/{app}/deploy/service/slo-rules.values.yaml\n" if env == "prod" else ""
    return f"""# {app} in {env}.
app: {app}
env: {env}
chart:
  version: {version}
  digest: {digest}
values:
  repoURL: https://github.com/{repo}.git
  revision: main
  files:
    - apps/{app}/deploy/service/values.yaml
{slo}    - apps/{app}/deploy/envs/{env}.yaml
"""


def add_probes(values: Path, app: str, env: str, hostnames: list[str]) -> None:
    """Add the env's hostnames to the end of appFrontDoorProbes."""
    new = "".join(
        f"  - {{ hostname: {h}, listener: http, path: /healthz }} # {app}-{env}\n"
        for h in hostnames
    )
    values.write_text(
        values.read_text().replace("appFrontDoorProbes: []\n", "appFrontDoorProbes:\n") + new
    )


def add_store(stores: Path, app: str) -> None:
    """Add the app's own store for its keys to the end of app-stores.yaml, as deploybot's."""
    if re.search(rf"^  name: {app}-reader$", stores.read_text(), flags=re.M):
        return
    header = f"# {'-' * (90 - len(app))} {app}"
    ca = "{ type: ConfigMap, name: kube-root-ca.crt, key: ca.crt, namespace: secret-store }"
    with stores.open("a") as f:
        f.write(
            f"""---

{header}
apiVersion: v1
kind: ServiceAccount
metadata:
  name: {app}-reader
  namespace: secret-store
automountServiceAccountToken: false # no pod runs as it: External Secrets requests a token
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: {app}-reader
  namespace: secret-store
rules:
  - apiGroups: [""]
    resources: [secrets]
    resourceNames: [{app}]
    verbs: [get]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: {app}-reader
  namespace: secret-store
roleRef: {{ apiGroup: rbac.authorization.k8s.io, kind: Role, name: {app}-reader }}
subjects:
  - {{ kind: ServiceAccount, name: {app}-reader, namespace: secret-store }}
---
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata:
  name: {app}
spec:
  provider:
    kubernetes:
      remoteNamespace: secret-store
      server:
        url: https://kubernetes.default.svc
        caProvider: {ca}
      auth:
        serviceAccount: {{ name: {app}-reader, namespace: secret-store }}
  conditions:
    - namespaceSelector:
        matchLabels: {{ easypeasyops.github.io/app: {app} }}
"""
        )


def slack_token() -> str | None:
    """The alerts bot's token: $SLACK_BOT_TOKEN, else Keychain's (none with KEYCHAIN=0)."""
    if token := os.environ.get("SLACK_BOT_TOKEN"):
        return token
    if os.environ.get("KEYCHAIN") == "0" or not shutil.which("security"):  # no Keychain
        return None
    found = subprocess.run(
        ["security", "find-generic-password", "-s", SLACK_KEYCHAIN_SERVICE, "-w"],
        capture_output=True,
        text=True,
    )
    return found.stdout.strip() or None


def slack(token: str, method: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Slack's answer to a method: POSTed with a JSON body, or a GET of the query in it."""
    url, data = f"{SLACK_API}/{method}", None
    if method == "conversations.list":  # a read method: Slack takes no JSON body for it
        url += "?" + urllib.parse.urlencode(body or {})
    else:
        data = json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310 # SLACK_API: Slack's https, or a test's
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
        answer: dict[str, Any] = json.load(response)
    return answer


def invitees(path: Path) -> list[str]:
    """The Slack member IDs in a file's slack.invite (platform.yaml, an app's alerts.yaml); none
    without the file."""
    if not path.is_file():
        return []
    return list((yaml.safe_load(path.read_text()) or {}).get("slack", {}).get("invite") or [])


def channel_id(token: str, name: str) -> str:
    """A public, unarchived channel's ID, by its name (scope channels:read)."""
    query = {"types": "public_channel", "exclude_archived": "true", "limit": "1000"}
    while True:
        answer = slack(token, "conversations.list", query)
        if not answer["ok"]:
            sys.exit(f"Slack refused to list channels: {answer.get('error')}")
        for channel in answer["channels"]:
            if channel["name"] == name:
                return str(channel["id"])
        if not (cursor := answer.get("response_metadata", {}).get("next_cursor")):
            sys.exit(
                f"Slack has #{name}, but archived or private: unarchive it or make it public "
                "(RUNBOOK, Slack alerts), or every send to it fails"
            )
        query["cursor"] = cursor


def create_channels(app: str, d: Path) -> bool:
    """Create #<app>-alerts-staging and -prod with the alerts bot (PT-259; its scope
    channels:manage); one that exists is kept. Then invite the platform's list and the app's
    (PT-270): already in counts as done, so a rerun invites only who is new. False, and
    nothing done, without a token. Slack says name_taken for an archived or private channel
    too: that stops it, as the routes would fail every send (RUNBOOK, Slack alerts)."""
    token = slack_token()
    if not token:
        return False
    people = invitees(PLATFORM / "platform.yaml")
    people += [p for p in invitees(d / f"apps/{app}/deploy/alerts.yaml") if p not in people]
    for env in ("staging", "prod"):
        name = f"{app}-alerts-{env}"
        answer = slack(token, "conversations.create", {"name": name})
        if not answer["ok"] and answer.get("error") != "name_taken":
            sys.exit(f"Slack refused #{name}: {answer.get('error')}")
        print(f"#{name}: {'created' if answer['ok'] else 'already there'}")
        channel = answer["channel"]["id"] if answer["ok"] else channel_id(token, name)
        for person in people:  # one at a time: Slack's already_in_channel names no one
            answer = slack(token, "conversations.invite", {"channel": channel, "users": person})
            if answer.get("error") == "not_in_channel":  # a channel made by hand
                sys.exit(f"#{name}: the bot is not in it: /invite @{PREFIX}-alerts there")
            if not answer["ok"] and answer.get("error") != "already_in_channel":
                sys.exit(f"Slack refused to invite {person} to #{name}: {answer.get('error')}")
            print(f"#{name}: {person} {'invited' if answer['ok'] else 'already in'}")
    return True


def add_routes(values: Path, app: str) -> None:
    """Add app to the `apps` routes' three lists, sorted (tests/test_alerting.py: they agree)."""
    text, found = APPS_LIST.subn(
        lambda m: m[1] + "|".join(sorted(set(m[2].split("|")) | {app})) + m[3],
        values.read_text(),
    )
    if found != 3:
        sys.exit(f"{values} has {found} `apps` route lists, not 3")
    values.write_text(text)


def add_unrouted(unrouted: Path, app: str) -> None:
    """Add app to the end of unroutedApps: check-apps.py fails an app no route names unless
    it is there, with why."""
    text = unrouted.read_text().replace("unroutedApps: {}\n", "unroutedApps:\n")
    unrouted.write_text(text + f"  {app}: no Slack channels yet (new-app.py staging made none)\n")


def add_env(
    root: Path,
    app: str,
    repo: str,
    env: str,
    chart: tuple[str, str],
    hosts: list[str],
    routes: bool = False,
) -> None:
    """Add <env> to apps/<app>/ in the platform checkout at root; staging also adds the store,
    and the app to the `apps` routes, or without routes (no channels) to unroutedApps."""
    envs_dir = root / f"apps/{app}/envs"
    envs_dir.mkdir(parents=True, exist_ok=True)
    (envs_dir / f"{env}.yaml").write_text(env_yaml(app, repo, env, *chart))
    envs = sorted(p.stem for p in envs_dir.glob("*.yaml"))[::-1]  # staging, prod
    (root / f"apps/{app}/project.yaml").write_text(project_yaml(app, repo, envs))
    add_probes(root / PROBES.relative_to(PLATFORM), app, env, hosts)
    if env == "staging":
        add_store(root / STORES.relative_to(PLATFORM), app)
        if routes:
            add_routes(root / ROUTES.relative_to(PLATFORM), app)
        else:
            add_unrouted(root / UNROUTED.relative_to(PLATFORM), app)


def platform_pr(
    app: str,
    repo: str,
    d: Path,
    env: str,
    chart: tuple[str, str],
    env_file: Path | None = None,
    local: bool = False,
    routes: bool = False,
    merge: bool = True,
) -> None:
    """The platform PR that adds <env> to apps/<app>/; auto-merges unless it is prod or not merge.

    Staging's also adds the app's store, and with routes, the app to the `apps` routes;
    without, to unroutedApps.
    With env_file, it waits for that merge and loads the file's keys, with load-app-env.sh
    from the PR's own worktree: it has the store.
    Local: the files go into this checkout, uncommitted, and the keys load at once.
    """
    hosts = yaml.safe_load((d / f"apps/{app}/deploy/envs/{env}.yaml").read_text())["gateway"][
        "hostnames"
    ]
    if local:
        add_env(PLATFORM, app, repo, env, chart, hosts)
        print(f"wrote apps/{app}/ ({env}) and {app}'s store into {PLATFORM}, uncommitted")
        if env_file:
            load = PLATFORM / "scripts/load-app-env.sh"
            print(run("bash", str(load), app, str(env_file)), end="")
        return
    run("git", "fetch", "origin", "main", cwd=PLATFORM)
    branch = f"apps-{app}-{env}"
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "platform"
        run("git", "worktree", "add", "-b", branch, str(wt), "origin/main", cwd=PLATFORM)
        try:
            add_env(wt, app, repo, env, chart, hosts, routes)
            run(
                "uv",
                "run",
                "--quiet",
                "--script",
                "scripts/check-apps.py",
                "--out",
                str(Path(tmp) / "renders"),
                cwd=wt,
            )
            title = f"apps: {app} in {env}"
            run("git", "add", "-A", cwd=wt)
            run("git", "commit", "-m", title, cwd=wt)
            body = (
                f"Adds {app}'s {env} environment: `apps/{app}/envs/{env}.yaml` (service chart "
                f"{chart[0]}), the `{app}-{env}` namespace in its project, and a front-door "
                f"probe for {', '.join(hosts)}.\n\nOn the cluster: Argo CD creates the "
                f"`{app}-{env}` namespace and deploys {app} there; the blackbox exporter "
                "starts probing it."
            )
            if env == "staging":
                body += (
                    f" It also adds {app}'s own store for its keys "
                    "(`deploy/secrets/app-stores.yaml`), which only its namespaces may use."
                )
            if routes:
                body += (
                    f" And it adds {app} to Alertmanager's `apps` routes "
                    "(`deploy/kind/monitoring-values.yaml`): its alerts post to "
                    f"#{app}-alerts-staging and #{app}-alerts-prod, which new-app.py created."
                )
            elif env == "staging":
                body += (
                    f" It lists {app} in `apps/unrouted-apps.yaml`: no Slack channels yet, so "
                    "its alerts stay in Alertmanager."
                )
            if env == "prod":
                body += f"\n\nChanges an `envs/prod.yaml`: no auto-merge, {OWNER} merges it."
            if not merge:
                body += (
                    "\n\nOpened with `--no-merge` (a ztest- app, the onboarding run's or a cloud "
                    "run's): it closes unmerged, so none of this reaches prod's cluster."
                )
            pr = open_pr(SLUG, wt, branch, title, body, auto=env != "prod" and merge)
            if env_file:
                wait_merged(pr, SLUG)
                print(run("bash", str(wt / "scripts/load-app-env.sh"), app, str(env_file)), end="")
        finally:
            run("git", "worktree", "remove", "--force", str(wt), cwd=PLATFORM)
            run("git", "branch", "-D", branch, cwd=PLATFORM)


def drop_blocks(path: Path, header: str, names: list[str]) -> set[str]:
    """Drop each block in a YAML file that mentions apps/<name> for any of names; return their keys.

    A block is a line matching header, the lines indented deeper under it, and the comment
    lines right above it. Text, not YAML, so the comments everywhere else stay.
    """
    lines = path.read_text().splitlines(keepends=True)
    out, dropped, i = [], set(), 0
    while i < len(lines):
        if not re.match(header, lines[i]):
            out.append(lines[i])
            i += 1
            continue
        indent = len(lines[i]) - len(lines[i].lstrip())
        end = i + 1
        while end < len(lines) and (
            not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > indent
        ):
            end += 1
        if any(f"apps/{n}" in "".join(lines[i:end]) for n in names):
            dropped.add(lines[i].strip().rstrip(":"))
            while out and out[-1].strip().startswith("#"):  # its comment
                out.pop()
        else:
            out.extend(lines[i:end])
        i = end
    path.write_text("".join(out))
    return dropped


def keep_one(d: Path, kept: str) -> None:
    """Delete every template but apps/<kept>/, with its CI jobs and Dependabot entries."""
    others = sorted(p.name for p in (d / "apps").iterdir() if p.is_dir() and p.name != kept)
    for o in others:
        run("git", "rm", "-rq", f"apps/{o}", cwd=d)
    ci = d / ".github/workflows/ci.yml"
    jobs = drop_blocks(ci, r"  [a-z0-9-]+:$", others)
    ci.write_text(
        re.sub(
            r"^(\s*needs: \[)(.*)\]$",
            lambda m: m[1] + ", ".join(n for n in m[2].split(", ") if n not in jobs) + "]",
            ci.read_text(),
            flags=re.M,
        )
    )
    drop_blocks(d / ".github/dependabot.yaml", r"  - package-ecosystem:", others)


def create(
    app: str,
    repo: str,
    d: Path,
    template: str,
    lang: str,
    version: str,
    ref: str | None,
    local: bool,
    team: str | None = None,
) -> None:
    placeholder = f"{lang}-template"
    if team and not local:  # a wrong slug stops here, before there is a repo to clean up
        run("gh", "api", f"orgs/{ORG}/teams/{team}", "--silent")
    if local:  # read only: a clone of the template, no repo of the app's
        branch = ["--branch", ref] if ref else []
        run("gh", "repo", "clone", template, str(d), "--", "-q", *branch)
    else:
        new = ["gh", "repo", "create", repo, "--public", "--template", template, "--clone"]
        run(*new, cwd=d.parent)
        name = repo.split("/")[1]
        if d.name != name:
            (d.parent / name).rename(d)
    if not (d / f"apps/{placeholder}").is_dir():
        have = ", ".join(sorted(p.name for p in (d / "apps").iterdir()))
        sys.exit(f"{template} has no apps/{placeholder}/, only: {have}")
    keep_one(d, placeholder)
    run("git", "mv", f"apps/{placeholder}", f"apps/{app}", cwd=d)
    for f in run("git", "grep", "-l", "-e", placeholder, "-e", template, cwd=d).split():
        p = d / f
        # The template's repo first (its URLs, the image's <repo> part), then the app.
        p.write_text(p.read_text().replace(template, repo).replace(placeholder, app))
    appdir = d / f"apps/{app}"
    for lockfile, cmd in LOCKFILES.items():
        if (appdir / lockfile).exists():
            run(*cmd, cwd=appdir)
    lock = (d / "platform.lock").read_text().split("@")[-1].strip()
    run("git", "fetch", "origin", lock, cwd=PLATFORM)
    with tempfile.TemporaryDirectory() as tmp:
        gen = Path(tmp) / "gen_slo_rules.py"
        gen.write_text(run("git", "show", f"{lock}:scripts/gen_slo_rules.py", cwd=PLATFORM))
        run(
            "uv",
            "run",
            "--script",
            str(gen),
            "--spec",
            "deploy/prometheus/slos.yaml",
            "--values",
            "--out",
            "deploy/service/slo-rules.values.yaml",
            cwd=appdir,
        )
    run("git", "add", "-A", cwd=d)
    run("git", "commit", "-m", f"Start {app} from {template}", cwd=d)
    if local:
        print(f"\n{app} is in {d}, committed locally. Next: new-app.py staging {app} --local")
        return
    run("git", "push", "origin", "main", cwd=d)
    run(
        "gh",
        "repo",
        "edit",
        repo,
        "--enable-squash-merge",
        "--enable-merge-commit=false",
        "--enable-rebase-merge=false",
        "--enable-auto-merge",
        "--delete-branch-on-merge",
    )
    ruleset: dict[str, Any] = {
        "name": "main",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [{"context": "ci"}],
                },
            }
        ],
    }
    subprocess.run(
        ["gh", "api", "-X", "POST", f"repos/{repo}/rulesets", "--input", "-"],
        input=json.dumps(ruleset),
        text=True,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    tag = f"{app}/v{version}"
    run("git", "tag", tag, cwd=d)
    run("git", "push", "origin", tag, cwd=d)
    # After the tag: a refused grant leaves a released repo, and the command to finish it.
    grant = ["gh", "api", "-X", "PUT", f"orgs/{ORG}/teams/{team or '<team>'}/repos/{repo}"]
    grant += ["-f", "permission=push"]
    if team:
        run(*grant)
        print(f"{team} can push to {repo}.")
    else:
        print(f"No --team: to let the app's team push to {repo}, run\n  {' '.join(grant)}")
    same_repo = "" if repo == f"{ORG}/{app}" else f" --repo {repo.split('/')[1]}"
    print(
        f"\nTagged {tag}: release.yml is releasing the image. "
        f"Next: new-app.py staging {app}{same_repo}"
    )


def staging(
    app: str, repo: str, d: Path, env_file: Path | None, local: bool, merge: bool = True
) -> None:
    # Alertmanager posts only for the apps its `apps` routes list (PT-235): a channel Slack
    # doesn't have would fail every send and raise a critical alert. So the channels come
    # first, and the routes only once they exist. The release run before them: no channels
    # for an app that was never created.
    release_run = None if local else find_release_run(repo)  # local: the image is a local build
    channels = not local and create_channels(app, d)
    if release_run:
        release(app, repo, d, release_run)
    tags = json.loads(run("gh", "release", "list", "-R", SLUG, "-L", "50", "--json", "tagName"))
    chart_tag = next(t["tagName"] for t in tags if t["tagName"].startswith("service/v"))
    body = json.loads(run("gh", "release", "view", chart_tag, "-R", SLUG, "--json", "body"))["body"]
    chart_digest = DIGEST.search(body)
    if not chart_digest:
        sys.exit(f"{chart_tag}'s notes have no chart digest")
    chart = (chart_tag.removeprefix("service/v"), chart_digest[0])
    platform_pr(app, repo, d, "staging", chart, env_file, local, routes=channels, merge=merge)
    if channels:
        print(
            f"\n{app}'s alerts post to #{app}-alerts-staging and #{app}-alerts-prod once the "
            "platform PR has merged"
        )
    else:
        print(
            f"\n{app}'s alerts stay in Alertmanager until it has Slack channels: create "
            f"#{app}-alerts-staging and #{app}-alerts-prod, then add {app} to the `apps` "
            "routes in deploy/kind/monitoring-values.yaml and take it off "
            "apps/unrouted-apps.yaml (RUNBOOK, Slack alerts)"
        )
    if not env_file:
        when = "In" if local else "Once the PR above has merged, pull it into"
        print(
            f"\n{app}'s keys are not loaded yet. {when} the platform checkout ({PLATFORM}) "
            f"{'' if local else 'and '}run: scripts/load-app-env.sh {app} <dotenv file>"
        )


def find_release_run(repo: str) -> dict[str, Any]:
    """The app's newest release.yml run. GitHub lists the run for the tag create pushed only
    some seconds later, so it waits up to 2 minutes (PT-291: staging right after create)."""
    cmd = ["gh", "run", "list", "-R", repo, "--workflow", "release.yml", "-L", "1"]
    for _ in range(24):
        if runs := json.loads(run(*cmd, "--json", "databaseId,status")):
            return dict(runs[0])
        time.sleep(5)
    sys.exit(f"no release.yml run in {repo}: run `new-app.py create` first")


def release(app: str, repo: str, d: Path, release_run: dict[str, Any]) -> None:
    """Wait for the app's first release and deploy its image digest to staging, with a PR."""
    if release_run["status"] != "completed":
        run("gh", "run", "watch", str(release_run["databaseId"]), "-R", repo, "--exit-status")
    rel = json.loads(run("gh", "release", "view", "-R", repo, "--json", "tagName,body"))
    digest = DIGEST.search(rel["body"])
    if not digest:
        sys.exit(f"{rel['tagName']}'s notes have no image digest")
    set_app_digest(app, repo, d, "staging", digest[0], rel["tagName"].split("/v")[-1])


def prod(app: str, repo: str, d: Path) -> None:
    run("git", "pull", "--ff-only", cwd=d)
    digest = yaml.safe_load((d / f"apps/{app}/deploy/envs/staging.yaml").read_text())["image"][
        "digest"
    ]
    if not digest:
        sys.exit("staging runs no release yet: run `new-app.py staging` first")
    # The release staging runs: the newest one whose notes hold staging's digest.
    tags = json.loads(run("gh", "release", "list", "-R", repo, "--json", "tagName"))
    version = next(
        t["tagName"].split("/v")[-1]
        for t in tags
        if digest
        in json.loads(run("gh", "release", "view", t["tagName"], "-R", repo, "--json", "body"))[
            "body"
        ]
    )
    set_app_digest(app, repo, d, "prod", digest, version)
    run("git", "fetch", "origin", "main", cwd=PLATFORM)
    staging_env = run("git", "show", f"origin/main:apps/{app}/envs/staging.yaml", cwd=PLATFORM)
    chart = yaml.safe_load(staging_env)["chart"]
    platform_pr(app, repo, d, "prod", (chart["version"], chart["digest"]))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("step", choices=["create", "staging", "prod"])
    p.add_argument("app", help="lowercase letters, digits and dashes")
    p.add_argument("--repo", help="the app's repo in the org (default: <app>)")
    p.add_argument("--dir", type=Path, help="the app's checkout (default: ./<repo>)")
    p.add_argument("--template", default=f"{ORG}/app-template", help="create: the template repo")
    p.add_argument("--lang", help="create: the template to keep, apps/<lang>-template")
    p.add_argument("--version", default="0.1.0", help="create: the first release")
    p.add_argument("--env-file", type=Path, help="staging: the app's keys, a dotenv file")
    p.add_argument("--local", action="store_true", help="create, staging: change nothing on GitHub")
    p.add_argument("--template-ref", help="create --local: the template's branch, tag or commit")
    p.add_argument("--no-merge", action="store_true", help="staging: no auto-merge for its PR")
    p.add_argument("--team", help="create: the org team (its slug) that gets push on the repo")
    a = p.parse_args()
    if a.no_merge and (a.step != "staging" or a.local or a.env_file):
        sys.exit("--no-merge is for staging alone, without --local (no PR) or --env-file (a merge)")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.app):
        sys.exit(f"{a.app}: an app name is lowercase letters, digits and dashes")
    repo = f"{ORG}/{a.repo or a.app}"
    d = (a.dir or Path.cwd() / repo.split("/")[1]).resolve()
    if a.template_ref and not (a.local and a.step == "create"):
        sys.exit("--template-ref is for create --local: a new repo starts from the default branch")
    if a.local and a.step == "prod":
        sys.exit(f"--local is for create and staging: prod is {OWNER}'s merge")
    if a.team and a.step != "create":
        sys.exit("--team is for create: the team's access is set when the repo is made")
    if a.team and not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", a.team):
        sys.exit(f"{a.team}: a team slug is lowercase letters, digits, dashes and underscores")
    if a.step == "create":
        if not a.lang:
            sys.exit("create needs --lang: which apps/<lang>-template to start from")
        create(a.app, repo, d, a.template, a.lang, a.version, a.template_ref, a.local, a.team)
    elif a.step == "staging":
        if a.env_file and not a.env_file.is_file():
            sys.exit(f"--env-file: no such file: {a.env_file}")
        staging(a.app, repo, d, a.env_file and a.env_file.resolve(), a.local, not a.no_merge)
    else:
        prod(a.app, repo, d)


if __name__ == "__main__":
    main()
