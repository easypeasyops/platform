#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Check apps/: what Argo CD will do with every env file, before it does it.

    uv run --script scripts/check-apps.py --out <dir>   # renders land in <dir>/<app>-<env>.yaml
    VERIFY=1 ...                                        # also gh attestation verify each digest

For each apps/<app>/envs/<env>.yaml (the ApplicationSet's input):
  1. it has app, env, chart.version, chart.digest, values.repoURL/revision/files, and its
     app and env match its path;
  2. apps/<app>/project.yaml exists and allows the app's namespace (<app>-<env>) as a
     destination and as the Namespace its Application creates, its values repo, the service
     chart and the platform's repo (the namespace's baseline);
  3. the chart digest is published, and is the version the file says; with VERIFY=1, the
     platform's release workflow signed it (gh attestation verify, as the file asks);
  4. the chart at that digest renders with the app's values files, fetched from its repo at
     the named revision and layered in order, as Argo CD will render them; a tool's values
     in this repo are read from the checkout, so a PR's own change renders. The renders are
     written to --out for kubeconform;
  5. a render with the chart's rbac.clusterRead objects (a ClusterRole and its binding) is
     from an app in CLUSTER_READ_APPS whose project allows them by name. Argo CD refuses to
     sync any other: the project is what enforces the list, this says so before it does.
  6. `enabled`, if set, is true or false; an environment that is off (false: the chart's
     `suspended`, PT-126) pins a chart that has it, and renders as Argo CD will, suspended.
Then, across every app: 7. each hostname their HTTPRoutes serve is probed through the front
door, on the listener the route is on, and nothing else is but the tools' own routes
(appFrontDoorProbes, apps/front-door-probes.yaml; frontDoorProbes, the tools' and
servicemonitor's, deploy/argocd/platform/values.yaml). An environment that is off answers
nothing: its hostnames are probed by nobody, or the probe would alert. 8. Each app
environment's namespace is in every one of Alertmanager's `apps` routes, which send its
alerts to #<app>-alerts-<env> (deploy/kind/monitoring-values.yaml), unless its app is in
unroutedApps (apps/unrouted-apps.yaml), which says why; an ops environment's needn't be. And
those routes name no app without apps/<app>/envs: a removed app leaves them too (PT-355).
9. Every selector in an app's PrometheusRules has a `namespace` matcher that limits it to the
app's own namespaces (PT-336): `=` one of them, or `=~` a regex starting `<app>-` that matches
one of them and no other app's. Without it a rule reads every app's series of that name, and
fires for their namespaces under this app's name. The platform's cluster-wide series
(`platform:*`) need none. 10. Every ServiceMonitor has a sampleLimit (PT-379), once the app pins
a chart that sets one.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts/lib"))
import github_raw  # noqa: E402

GITHUB = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]  # PT-279
SLUG = f"{GITHUB['org']}/{GITHUB['repo']}"
CHART = f"oci://ghcr.io/{GITHUB['org']}/charts/service"
PLATFORM = f"https://github.com/{SLUG}.git"  # deploy/app-namespace
SIGNER = f"{SLUG}/.github/workflows/release-chart.yml"
# The apps that may set the service chart's rbac.clusterRead: read access, in every
# namespace, to the monitoring objects and to namespaces. Adding one is a review of what it
# does with that; its project.yaml then lists cluster_read_objects() for each namespace.
CLUSTER_READ_APPS = frozenset({"servicemonitor"})
RBAC = "rbac.authorization.k8s.io"
# The front door's probes: the apps' (a values file of the platform chart, in apps/ so that
# registering an app doesn't run the app e2e) and the tools' (the chart's own values).
APP_PROBES = "apps/front-door-probes.yaml"
TOOL_PROBES = "deploy/argocd/platform/values.yaml"
# Alertmanager's `apps` routes (PT-99, PT-235), and the apps they leave out on purpose (PT-298).
ROUTES = "deploy/kind/monitoring-values.yaml"
UNROUTED = "apps/unrouted-apps.yaml"
# The environments no `apps` route names: an ops app (<app>-ops) is one of the platform's own
# tools, whose alerts go to the platform's receivers by severity, not to an app channel.
UNROUTED_ENVS = frozenset({"ops"})
MATCHER = re.compile(r'(\w+)\s*(=~|=)\s*"(.*)"')
# The apps in such a matcher's value: `(a|b)-(prod|staging)`, or one <app>-<env>.
ROUTED_APPS = re.compile(r"\(?([a-z0-9|-]+?)\)?-(?:\(prod\|staging\)|prod|staging)")
# 9. PromQL, as far as finding its selectors needs: strings whole (a value can hold braces),
# names (colons included), numbers and durations, the matchers' operators, anything else.
PROMQL_TOKEN = re.compile(
    r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`[^`]*`|[a-zA-Z_:][\w:]*|\d[\w.]*|=~|!=|!~|\S'
)
# Words followed by a list of label names, not metrics: by (namespace), on (), group_left.
LABEL_LISTS = frozenset({"by", "without", "on", "ignoring", "group_left", "group_right"})
# Operators and aggregations that may stand without a "(" after them.
PROMQL_WORDS = frozenset(
    {"and", "or", "unless", "bool", "offset", "atan2", "inf", "nan", "sum", "min", "max",
     "avg", "group", "stddev", "stdvar", "count", "count_values", "bottomk", "topk",
     "quantile", "limitk", "limit_ratio"}
)  # fmt: skip
# The platform's cluster-wide recorded series, with no namespace (the sleep signal, PT-266).
PLATFORM_SERIES = "platform:"
# The first service chart with `suspended`, which an env file's `enabled: false` sets.
SUSPENDED_SINCE = (1, 9, 0)
# The first service chart whose ServiceMonitor has a sampleLimit (PT-379).
SAMPLE_LIMIT_SINCE = (1, 16, 0)
errors: list[str] = []
# Every app route's hostname: the listener it is on, and the env file that serves it.
hostnames: dict[str, tuple[str, str]] = {}
# The hostnames of environments that are off: the env file that serves each.
off_hostnames: dict[str, str] = {}
# Every env file's app and env.
app_envs: dict[str, tuple[str, str]] = {}


def fail(where: str, msg: str) -> None:
    errors.append(f"{where}: {msg}")
    print(f"::error::{where}: {msg}", file=sys.stderr)


def run(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def raw_url(repo: str, revision: str, path: str) -> str:
    """A file in a public GitHub repo at a revision."""
    prefix = "https://github.com/"
    if not (repo.startswith(prefix) and repo.endswith(".git")):
        raise ValueError(
            f"values.repoURL must be https://github.com/<owner>/<repo>.git, not {repo}"
        )
    return f"https://raw.githubusercontent.com/{repo[len(prefix) : -len('.git')]}/{revision}/{path}"


def values_file(repo: str, revision: str, path: str) -> bytes:
    """A values file as Argo CD will read it. This repo's (a tool's) come from the checkout,
    so a PR's own change is what renders with its pinned chart (PT-325); an app repo's are
    fetched at the revision its env file names."""
    if repo == PLATFORM:
        return (ROOT / path).read_bytes()
    return github_raw.read(raw_url(repo, revision, path))


def cluster_read_objects(namespace: str) -> list[dict[str, str]]:
    """What rbac.clusterRead renders cluster-scoped in a namespace, as a project's
    clusterResourceWhitelist names it (charts/service/templates/rbac.yaml)."""
    name = f"{namespace}-cluster-read"
    return [{"group": RBAC, "kind": k, "name": name} for k in ("ClusterRole", "ClusterRoleBinding")]


def check_cluster_read(where: str, app: str, project: dict[str, Any], docs: list[Any]) -> None:
    """5. Only an app on the list renders cluster-wide access, and its project allows it."""
    allowed = project.get("clusterResourceWhitelist", [])
    for doc in docs:
        if doc["kind"] not in ("ClusterRole", "ClusterRoleBinding"):
            continue
        what = f"{doc['kind']} {doc['metadata']['name']}"
        if app not in CLUSTER_READ_APPS:
            fail(where, f"renders {what} (rbac.clusterRead), but {app} isn't in CLUSTER_READ_APPS")
        elif {"group": RBAC, "kind": doc["kind"], "name": doc["metadata"]["name"]} not in allowed:
            fail(where, f"project {app} doesn't allow {what}: Argo CD would refuse the sync")


def check_sample_limit(where: str, docs: list[Any]) -> None:
    """10. Prometheus refuses a scrape over a limit, on every ServiceMonitor (PT-379)."""
    for doc in (d for d in docs if d["kind"] == "ServiceMonitor"):
        if not doc["spec"].get("sampleLimit"):
            fail(where, f"ServiceMonitor {doc['metadata']['name']} has no sampleLimit")


def unscoped_selectors(expr: str, app: str, own: set[str], others: set[str]) -> list[str]:
    """The selectors in a PromQL expression without a namespace matcher limiting them to
    `own` (the app's namespaces): each by its metric name, or `{...}` without one, once."""
    tokens = PROMQL_TOKEN.findall(expr)
    found: list[str] = []
    i = 0
    while i < len(tokens):
        part = tokens[i]
        i += 1
        following = tokens[i] if i < len(tokens) else ""
        if part == "[":  # a range or a subquery: durations, not metrics
            i = tokens.index("]", i) + 1
            continue
        if part in LABEL_LISTS:
            if following == "(":
                i = tokens.index(")", i) + 1
            continue
        name = ""
        if re.fullmatch(r"[a-zA-Z_:][\w:]*", part):
            if part in PROMQL_WORDS or following == "(":
                continue  # an operator, a function or an aggregation
            name = part
            if following == "{":
                i += 1
        elif part != "{":
            continue
        matchers: list[tuple[str, str, str]] = []
        if tokens[i - 1] == "{":
            end = tokens.index("}", i)
            body = tokens[i:end]
            matchers = [
                (body[j], body[j + 1], body[j + 2][1:-1])
                for j in range(len(body) - 2)
                if body[j + 1] in ("=", "!=", "=~", "!~") and body[j + 2][:1] in "\"'`"
            ]
            i = end + 1
        what = name or "{" + ", ".join(f'{k}{op}"{v}"' for k, op, v in matchers) + "}"
        if name.startswith(PLATFORM_SERIES) or what in found:
            continue
        if not any(_scoped(op, v, app, own, others) for k, op, v in matchers if k == "namespace"):
            found.append(what)
    return found


def _scoped(op: str, value: str, app: str, own: set[str], others: set[str]) -> bool:
    """A namespace matcher that selects only the app's own namespaces, and at least one."""
    if op == "=":
        return value in own
    if op != "=~" or not value.startswith(f"{app}-") or _top_level_or(value):
        return False
    matches = [n for n in own | others if re.fullmatch(value, n)]
    return bool(matches) and set(matches) <= own


def _top_level_or(regex: str) -> bool:
    """Whether a regex has an alternative outside any group: `<app>-x|.*` isn't the app's."""
    depth, escaped = 0, False
    for c in regex:
        if escaped:
            escaped = False
        elif c == "\\":
            escaped = True
        elif c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif c == "|" and depth == 0:
            return True
    return False


def check_rule_scope(
    where: str, app: str, docs: list[Any], own: set[str], others: set[str]
) -> None:
    """9. One error per rule of the app's PrometheusRules with an unscoped selector (PT-336)."""
    for doc in (d for d in docs if d["kind"] == "PrometheusRule"):
        for group in doc["spec"]["groups"]:
            for rule in group["rules"]:
                try:
                    selectors = unscoped_selectors(str(rule["expr"]), app, own, others)
                except ValueError:  # an unclosed (, [ or {: Prometheus refuses it anyway
                    selectors = ["an expression it can't parse"]
                if not selectors:
                    continue
                name = rule.get("alert") or rule.get("record")
                fail(
                    where,
                    f"{doc['metadata']['name']} {name} reads {', '.join(selectors)} "
                    f'without a namespace matcher for {app}\'s namespaces (namespace=~"{app}-.*")',
                )


def check(env_file: Path, out: Path) -> None:
    where = str(env_file.relative_to(ROOT))
    spec: dict[str, Any] = yaml.safe_load(env_file.read_text())
    try:
        app, env = spec["app"], spec["env"]
        version, digest = spec["chart"]["version"], spec["chart"]["digest"]
        repo, revision, files = (spec["values"][k] for k in ("repoURL", "revision", "files"))
    except (KeyError, TypeError) as e:
        return fail(where, f"missing field {e}")
    if (app, env) != (env_file.parent.parent.name, env_file.stem):
        return fail(where, f"app/env {app}/{env} don't match the path")
    app_envs[where] = (app, env)

    # 6. On or off, and off only with a chart that can be.
    enabled = spec.get("enabled", True)
    if not isinstance(enabled, bool):
        return fail(where, f"enabled must be true or false, not {enabled!r}")
    release = tuple(int(n) for n in str(version).split("."))
    if not enabled and release < SUSPENDED_SINCE:
        since = ".".join(map(str, SUSPENDED_SINCE))
        fail(where, f"enabled: false needs service chart {since} or later, not {version}")

    # 2. The app's project lets this Application do what it will do.
    project_file = env_file.parent.parent / "project.yaml"
    if not project_file.exists():
        return fail(where, f"no {project_file.relative_to(ROOT)}")
    project = yaml.safe_load(project_file.read_text())["spec"]
    namespace = f"{app}-{env}"
    if namespace not in {d.get("namespace") for d in project.get("destinations", [])}:
        fail(where, f"project {app} doesn't allow namespace {namespace}")
    created = {"group": "", "kind": "Namespace", "name": namespace}
    if created not in project.get("clusterResourceWhitelist", []):
        fail(where, f"project {app} doesn't let its Application create namespace {namespace}")
    for source in (CHART, repo, PLATFORM):
        if source not in project.get("sourceRepos", []):
            fail(where, f"project {app} doesn't allow source {source}")

    # 3. The digest is a published release of the version the file names.
    try:
        published = yaml.safe_load(run("helm", "show", "chart", f"{CHART}@{digest}"))
    except subprocess.CalledProcessError as e:
        return fail(where, f"chart {digest} isn't published: {e.stderr.strip()}")
    if published.get("version") != version:
        fail(where, f"chart {digest} is version {published.get('version')}, not {version}")
    if os.environ.get("VERIFY") == "1":
        verify = subprocess.run(
            ["gh", "attestation", "verify", f"{CHART}@{digest}", "--repo", SLUG,
             "--signer-workflow", SIGNER],
            capture_output=True, text=True,
        )  # fmt: skip
        if verify.returncode != 0:
            fail(where, f"chart {digest}'s provenance doesn't verify: {verify.stderr.strip()}")

    # 4. It renders, with the app's values from its repo, as Argo CD will.
    with tempfile.TemporaryDirectory() as tmp:
        args: list[str] = []
        for i, path in enumerate(files):
            local = Path(tmp) / f"{i}-{Path(path).name}"
            try:
                local.write_bytes(values_file(repo, revision, path))
            except Exception as e:
                return fail(where, f"values file {path} at {repo}@{revision}: {e}")
            args += ["--values", str(local)]
        if not enabled:  # the ApplicationSet's parameter
            args += ["--set", "suspended=true"]
        try:
            rendered = run(
                "helm", "template", app, f"{CHART}@{digest}", "--namespace", namespace, *args,
                "--kube-version", "1.37.0",
                "--api-versions", "monitoring.coreos.com/v1/ServiceMonitor",
                "--api-versions", "monitoring.coreos.com/v1/PodMonitor",
                "--api-versions", "monitoring.coreos.com/v1/PrometheusRule",
            )  # fmt: skip
        except subprocess.CalledProcessError as e:
            return fail(where, f"doesn't render: {e.stderr.strip()}")
    (out / f"{namespace}.yaml").write_text(rendered)
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    check_cluster_read(where, app, project, docs)
    if release >= SAMPLE_LIMIT_SINCE:
        check_sample_limit(where, docs)
    every = {f"{f.parent.parent.name}-{f.stem}" for f in ROOT.glob("apps/*/envs/*.yaml")}
    own = {f"{app}-{f.stem}" for f in env_file.parent.glob("*.yaml")}
    check_rule_scope(where, app, docs, own, every - own)
    for route in (d for d in docs if d["kind"] == "HTTPRoute"):
        # No sectionName: every listener that admits the namespace, for an app's the users'.
        listener = route["spec"]["parentRefs"][0].get("sectionName", "http")
        names = route["spec"].get("hostnames") or []
        if enabled:
            hostnames.update(dict.fromkeys(names, (listener, where)))
        else:
            off_hostnames.update(dict.fromkeys(names, where))
    kinds = sorted({d["kind"] for d in docs})
    state = "" if enabled else ", off"
    print(f"ok {where}: service {version}{state} renders {', '.join(kinds)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="where renders are written")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    env_files = sorted(ROOT.glob("apps/*/envs/*.yaml"))
    if not env_files:
        print("::error::no apps/*/envs/*.yaml", file=sys.stderr)
        return 1
    for env_file in env_files:
        check(env_file, args.out)
    apps = yaml.safe_load((ROOT / APP_PROBES).read_text())["appFrontDoorProbes"]
    tools = yaml.safe_load((ROOT / TOOL_PROBES).read_text())["frontDoorProbes"]
    check_probes(apps, tools)
    routes = yaml.safe_load((ROOT / ROUTES).read_text())["alertmanager"]["config"]["route"]
    unrouted = yaml.safe_load((ROOT / UNROUTED).read_text())["unroutedApps"] or {}
    check_routes(routes["routes"], unrouted)
    return 1 if errors else 0


def check_routes(routes: list[dict[str, Any]], unrouted: dict[str, str]) -> None:
    """8. Each app environment's alerts reach its channel: <app>-<env> matches every `apps`
    route, as its namespace and as its Application's name. One that doesn't keeps its alerts
    in Alertmanager or the stack's default receivers, and nobody hears. An app without its
    channels yet is in unroutedApps, with why (PT-235: a send to a missing channel fails); one
    listed there that the routes name is stale. So is an app the routes name that has no
    apps/<app>/envs (PT-355)."""
    apps_routes = [r for r in routes if r["receiver"] == "apps"]
    named = {
        app
        for route in apps_routes
        for m in map(MATCHER.fullmatch, route["matchers"])
        if m and m[1] in ("namespace", "name") and (found := ROUTED_APPS.fullmatch(m[3]))
        for app in found[1].split("|")
    }
    for app in sorted(named):
        if not (ROOT / "apps" / app / "envs").is_dir():
            fail(
                ROUTES,
                f"an `apps` route names {app}, which has no apps/{app}/envs: take it out of "
                "every `apps` route",
            )
    for app, why in sorted(unrouted.items()):
        if not isinstance(why, str) or not why.strip():
            fail(UNROUTED, f"unroutedApps has {app} without why")
    for where, (app, env) in sorted(app_envs.items()):
        if env in UNROUTED_ENVS:
            continue
        name = f"{app}-{env}"
        routed = sum(
            any(
                m[1] in ("namespace", "name")
                and (re.fullmatch(m[3], name) if m[2] == "=~" else m[3] == name)
                for m in map(MATCHER.fullmatch, route["matchers"])
                if m
            )
            for route in apps_routes
        )
        if app in unrouted and routed:
            fail(UNROUTED, f"unroutedApps has {app}, but the `apps` routes in {ROUTES} name {name}")
        elif app not in unrouted and routed < len(apps_routes):
            fail(
                ROUTES,
                f"{name} ({where}) is in {routed} of the {len(apps_routes)} `apps` routes: add "
                f"{app} to each, or to unroutedApps in {UNROUTED} with why",
            )


def check_probes(apps: list[dict[str, str]], tools: list[dict[str, str]]) -> None:
    """7. The front door's probes (the platform chart's Probes) and the apps' hostnames agree,
    listener included: a hostname nobody probes is a broken route nobody hears about; a probe
    of a hostname no route serves fails for good. The tools' own routes (deploy/kind/tools/)
    aren't an app's: tests/test_front_door.py holds their probes. Only when every app
    rendered: otherwise the list is short."""
    if errors:
        return
    # hostname -> (listener, the file and the list it is in)
    probed = {p["hostname"]: (p["listener"], APP_PROBES, "appFrontDoorProbes") for p in apps}
    probed |= {p["hostname"]: (p["listener"], TOOL_PROBES, "frontDoorProbes") for p in tools}
    tool_routes = {
        hostname
        for f in sorted((ROOT / "deploy/kind/tools").glob("*.yaml"))
        for route in yaml.safe_load_all(f.read_text())
        if route
        for hostname in route["spec"]["hostnames"]
    }
    for hostname, (listener, env_file) in sorted(hostnames.items()):
        # Not probed at all: a new app's hostname goes in the apps' list.
        got, where, key = probed.get(hostname, ("", APP_PROBES, "appFrontDoorProbes"))
        if got != listener:
            fail(where, f"{hostname} ({env_file}) is not in {key} on listener {listener}")
    for hostname in sorted(probed.keys() - hostnames.keys() - tool_routes):
        _, where, key = probed[hostname]
        if hostname in off_hostnames:
            off = off_hostnames[hostname]
            fail(where, f"{key} has {hostname}, but {off} is off: the probe would alert")
        else:
            fail(where, f"{key} has {hostname}, which no app's route serves")


if __name__ == "__main__":
    sys.exit(main())
