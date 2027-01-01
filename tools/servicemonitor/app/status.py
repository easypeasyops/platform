"""The read model behind `/api/status`: what a green target doesn't say. For every monitor
of `monitors.read()`, the alerts firing on it (Prometheus `/api/v1/alerts`) and the error
budget its SLOs have left; and the page's summary line.

An alert goes to every monitor of its `namespace` label: the monitors that scrape a target
there (a monitor's own namespace only while it has no target, because a monitor in argocd
can scrape pods in kyverno). The monitor that also scrapes the alert's `job` there (and its
`instance`, when the alert has one: the front-door probes share one job) gets it as a "job"
match, the others as a "namespace" match. The job alone can't decide: an alert on a
kube-state-metrics series carries kube-state-metrics's job with the namespace of the
object it is about. An alert that reaches no monitor (no namespace, or one nothing is
scraped in) is `unattached`; the summary counts it too. Watchdog is left out everywhere: it
fires all the time by design (the dead man's switch), so it says nothing about the cluster.
So are the alerts nobody is sent (PT-372): those with severity `none`, and those Alertmanager
is inhibiting. While Alertmanager doesn't answer, the inhibited ones are listed: one too many
beats a problem hidden. A silenced alert is still listed.

The budget is the series the platform's SLO dashboard shows, recorded by the rules that
its `scripts/gen_slo_rules.py` generates (a test reads the name from the generator's
output). It carries `namespace` and `slo`, no job: every monitor that scrapes the
namespace gets its SLOs. A budget counted over fewer than MIN_REQUESTS requests reads as NaN,
like one over none: the window is 30 days, but a rebuilt cluster's Prometheus starts empty,
and at a 99% objective four slow requests out of 200 read as -100%.

The replicas are each namespace's Deployments and StatefulSets, as kube-state-metrics sees
them, its Argo Rollouts, as their controller does, and its CloudNativePG databases (PT-359;
Jobs, CronJobs and a restore drill's scratch database left out): ready against desired, the
workloads short for the whole last minute, and those with none ready of one or more. The
minute is Prometheus's, not the app's: `min_over_time` of a workload's shortfall over a 1m
subquery, at the evaluation interval (15 s), is above 0 only if every point in it was, so a
rollout's brief dip shows in the count but isn't "short".

The containers are each namespace's restarts, OOM kills and memory headroom
(app/containers.py); the CronJobs, on time or not (app/cronjobs.py).

Like `monitors`: a query that fails keeps its last good answer and is marked stale; one
that has never answered leaves `alerts`, `slo`, `replicas`, `containers` or `cronjobs`
`null`, never "no alerts", a full budget, every pod ready, no restart or every CronJob
on time.
"""

import asyncio
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial
from typing import Any
from urllib.parse import quote

import httpx

from app import containers, cronjobs, monitors, refresh, upstream

log = logging.getLogger(__name__)

ALERTMANAGER_URL = os.environ.get("ALERTMANAGER_URL", "http://kps-alertmanager.monitoring.svc:9093")
BUDGET = "slo:error_budget_remaining:ratio"  # 1 = untouched, below 0 = overspent
EVENTS = "slo:sli_events:increase30d"  # the requests the budget is counted over
MIN_REQUESTS = 1000
TOO_FEW = f"fewer than {MIN_REQUESTS} requests in the SLO's window"
# The budget, NaN where its window holds too few requests (and where it holds none).
BUDGET_QUERY = f"{BUDGET} and on (namespace, slo) {EVENTS} >= {MIN_REQUESTS} or {BUDGET} * NaN"
# The platform's ApplicationSet puts it on every app namespace, next to monitors.APP_LABEL.
ENV_LABEL = "easypeasyops.github.io/env"
# Fires all the time by design, so Alertmanager's receiver can tell alerting is alive: never
# a problem, so never counted or shown (history's alerts row leaves it out too).
ALWAYS_FIRING = "Watchdog"
# A helper no route sends anywhere, such as CronJobRunFailedInhibitor: not a problem either.
NEVER_SENT = "none"
# The firing alerts as PromQL, for the past: Alertmanager doesn't say what it inhibited then.
FIRING = f'ALERTS{{alertstate="firing", alertname!="{ALWAYS_FIRING}", severity!="{NEVER_SENT}"}}'
# Prometheus's external label (the operator's default): only Alertmanager's copy of an alert has it.
EXTERNAL_LABEL = "prometheus"
_WORKLOAD = "namespace, deployment, statefulset, rollout, cluster"


def _rename(series: str, label: str, to: str) -> str:
    return f'label_replace({series}, "{to}", "$1", "{label}", "(.+)")'


def _rollouts(metric: str) -> str:
    """Per Rollout. The series' own `namespace` is the controller's; `max` because two
    controller pods, while it restarts, are still one Rollout."""
    each = f"max by (exported_namespace, name) ({metric})"
    return _rename(_rename(each, "exported_namespace", "namespace"), "name", "rollout")


# Per database, the instances it should have (deploy/kind/monitoring-values.yaml has
# kube-state-metrics say so). A suspended app's is hibernated: stopped on purpose, not short.
# A restore drill's scratch database has none ready while it restores, by design (PT-360).
_INSTANCES = 'cnpg_cluster_spec_instances{hibernation!="on", exported_namespace!="restore-drill"}'
_DATABASES = (
    f"max by (namespace, cluster) ({_rename(_INSTANCES, 'exported_namespace', 'namespace')})"
)
# Its ready instances: the pods it owns that are Ready. 0, not nothing, when it has no pod.
_OWNED = 'max by (namespace, pod, owner_name) (kube_pod_owner{owner_kind="Cluster"})'
_POD_READY = 'max by (namespace, pod) (kube_pod_status_ready{condition="true"})'
_INSTANCE_READY = _rename(
    f"{_OWNED} * on (namespace, pod) group_left () {_POD_READY}", "owner_name", "cluster"
)
_DATABASES_READY = (
    f"(sum by (namespace, cluster) ({_INSTANCE_READY}) and {_DATABASES} or {_DATABASES} * 0)"
)
_DESIRED = (
    "(kube_deployment_spec_replicas or kube_statefulset_replicas"
    f" or {_rollouts('rollout_info_replicas_desired')} or {_DATABASES})"
)
_READY = (
    "(kube_deployment_status_replicas_ready or kube_statefulset_status_replicas_ready"
    f" or {_rollouts('rollout_info_replicas_available')} or {_DATABASES_READY})"
)
_SHORTFALL = f"({_DESIRED} - on ({_WORKLOAD}) {_READY})"
REPLICAS = {  # each answers per namespace; a namespace it doesn't name has 0
    "ready": f"sum by (namespace) ({_READY})",
    "desired": f"sum by (namespace) ({_DESIRED})",
    "short": f"count by (namespace) (min_over_time({_SHORTFALL}[1m:]) > 0)",
    "none": f"count by (namespace) ({_DESIRED} >= 1 and on ({_WORKLOAD}) {_READY} == 0)",
}

_last_good: dict[str, tuple[str, Any]] = {}  # source -> (when it answered, what)
_cache: tuple[float, dict[str, Any]] | None = None  # the sources' state, for monitors.TTL


async def _get(path: str, **params: str) -> Any:
    async with httpx.AsyncClient(
        base_url=monitors.PROMETHEUS_URL, verify=upstream.TLS, transport=monitors.transport
    ) as client:
        response = await client.get(path, params=params)
    return response.raise_for_status().json()["data"]


async def query(promql: str, at: datetime | None) -> Any:
    return await _get("/api/v1/query", **upstream.query(promql, at))


def _alternatives(promql: str) -> list[str]:
    """What a condition joins with `or`, outside any bracket or string."""
    parts, depth, start = [], 0, 0
    for token in re.finditer(r'"(?:[^"\\]|\\.)*"|[({\[]|[)}\]]| or ', promql):
        if token[0] in "({[":
            depth += 1
        elif token[0] in ")}]":
            depth -= 1
        elif token[0] == " or " and not depth:
            parts.append(promql[start : token.start()])
            start = token.end()
    return [*parts, promql[start:]]


def condition(promql: str, value: str | None) -> tuple[str, int]:
    """An alert rule's PromQL, a line for each part it joins, and how many of its alternatives
    are left out as not the one that fires. An alternative that starts `series > 0.03 and` has
    that series' value, so one the alert's `value` doesn't fit isn't it: an SLO's burn rate
    over a day, when it is the one over three that fires."""

    def fits(part: str) -> bool:
        first = re.match(r"\(*[\w:]+(?:{[^}]*})? ([<>]=?) ([\d.e+-]+)(?= and |\)*$)", part)
        if value is None or not first:
            return True
        number, limit = float(value), float(first[2])
        return {
            ">": number > limit,
            ">=": number >= limit,
            "<": number < limit,
            "<=": number <= limit,
        }[first[1]]

    parts = _alternatives(promql)
    kept = [part for part in parts if fits(part)] or parts
    text = re.sub(r" (and|or|unless) ", r"\n\1 ", " or ".join(kept))
    return text, len(parts) - len(kept)


def alert(
    labels: dict[str, str],
    active_at: str,
    annotations: dict[str, str],
    value: str | None = None,
    rule: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`value` is what its condition reads now and `rule` the one that fires it, as Prometheus
    has them. None: unknown."""
    text, left_out = condition(rule["query"], value) if rule else (None, 0)
    return {
        "name": labels["alertname"],
        "severity": labels.get("severity"),
        "active_at": active_at,
        "summary": annotations.get("summary"),
        "description": annotations.get("description"),
        "value": value and f"{float(value):.4g}",
        "condition": text,
        "left_out": left_out,  # alternatives of the rule that aren't what fires it now
        "held_seconds": rule and rule["duration"],  # how long it holds before the alert fires
        "runbook_url": annotations.get("runbook_url"),
        "dashboard_path": annotations.get("dashboard_url"),  # under Grafana's address
        "labels": labels,
        # Under Prometheus's own address: its alerts page, filtered to this alert's rule.
        "prometheus_path": f"/alerts?search={quote(labels['alertname'])}",
    }


async def _inhibited() -> list[dict[str, str]]:
    """The labels, as Prometheus has them, of each alert Alertmanager is inhibiting now. None
    while it doesn't answer: never its last answer, which could hide a problem."""
    try:
        with upstream.timed("alertmanager"):
            async with httpx.AsyncClient(
                base_url=ALERTMANAGER_URL, verify=upstream.TLS, transport=monitors.transport
            ) as client:
                response = await client.get("/api/v2/alerts")
            alerts = response.raise_for_status().json()
    except httpx.HTTPError as exc:
        log.warning(
            "Alertmanager: %s; listing inhibited alerts too", str(exc) or type(exc).__name__
        )
        return []
    return [
        {k: v for k, v in a["labels"].items() if k != EXTERNAL_LABEL}
        for a in alerts
        if a["status"]["inhibitedBy"]
    ]


async def _rules() -> list[dict[str, Any]]:
    """The alert rules, each with its alerts. None of them while Prometheus doesn't say: an
    alert is listed without its condition then, never left out."""
    try:
        groups = (await _get("/api/v1/rules", type="alert"))["groups"]
    except httpx.HTTPError as exc:
        log.warning("Prometheus's rules: %s", str(exc) or type(exc).__name__)
        return []
    return [rule for group in groups for rule in group["rules"]]


async def _alerts() -> list[dict[str, Any]]:
    answer, inhibited, rules = await asyncio.gather(_get("/api/v1/alerts"), _inhibited(), _rules())
    # By the alert, not the rule's name: several rules can share one.
    rule_of = {tuple(sorted(a["labels"].items())): r for r in rules for a in r["alerts"]}
    return [
        alert(
            a["labels"],
            a["activeAt"],
            a["annotations"],
            a.get("value"),
            rule_of.get(tuple(sorted(a["labels"].items()))),
        )
        for a in answer["alerts"]
        if a["state"] == "firing"  # not pending: nobody has been told yet
        and a["labels"]["alertname"] != ALWAYS_FIRING
        and a["labels"].get("severity") != NEVER_SENT
        and a["labels"] not in inhibited
    ]


async def _budgets(at: datetime | None = None) -> list[dict[str, Any]]:
    budgets = []
    for series in (await query(BUDGET_QUERY, at))["result"]:
        remaining = float(series["value"][1])
        budgets.append(
            {
                "namespace": series["metric"].get("namespace"),
                "slo": series["metric"]["slo"],
                # NaN: too few requests in the window (or none) to count it over. Not a budget.
                "remaining": remaining if math.isfinite(remaining) else None,
            }
        )
    return sorted(budgets, key=lambda b: (str(b["namespace"]), b["slo"]))


async def _replicas(at: datetime | None = None) -> dict[str, dict[str, int]]:
    """Per namespace with a workload (REPLICAS): `ready`, `desired`, `short` and
    `none` (workloads)."""
    found: dict[str, dict[str, int]] = {}
    answers = await asyncio.gather(*(query(q, at) for q in REPLICAS.values()))
    for key, answer in zip(REPLICAS, answers, strict=True):
        for series in answer["result"]:
            counts = found.setdefault(series["metric"]["namespace"], dict.fromkeys(REPLICAS, 0))
            counts[key] = int(float(series["value"][1]))
    return found


async def _containers(at: datetime | None = None) -> dict[str, Any]:
    async def ask(promql: str) -> list[dict[str, Any]]:
        return (await query(promql, at))["result"]  # type: ignore[no-any-return]

    return await containers.read(ask)


async def _cronjobs(at: datetime | None = None) -> dict[str, list[dict[str, Any]]]:
    """Per namespace with a CronJob, each one's row (app/cronjobs.py)."""
    answers = await asyncio.gather(*(query(q, at) for q in cronjobs.QUERIES.values()))
    return cronjobs.shape(dict(zip(cronjobs.QUERIES, answers, strict=True)))


# The sources Prometheus answers for a past moment too (app/past.py), by name.
PAST: dict[str, Callable[[datetime | None], Awaitable[Any]]] = {
    "slo": _budgets,
    "replicas": _replicas,
    "containers": _containers,
    "cronjobs": _cronjobs,
}


async def _sources() -> dict[str, Any]:
    return await refresh.cached("status", _cache, monitors.TTL, _read)


async def _read() -> dict[str, Any]:
    global _cache
    fetches: dict[str, Callable[[], Awaitable[Any]]] = {
        "alerts": _alerts,
        **{source: partial(fetch, None) for source, fetch in PAST.items()},
    }
    answers = await asyncio.gather(
        *(monitors.read_source(_last_good, source, fetch) for source, fetch in fetches.items())
    )
    sources = dict(zip(fetches, answers, strict=True))
    _cache = (time.monotonic(), sources)
    return sources


def _job_monitors(alert: dict[str, Any], scraped: dict[str, list[dict[str, str]]]) -> set[str]:
    """The monitors that scrape the alert's job in its namespace: the one that scrapes its
    instance, if any does."""
    labels = alert["labels"]
    if "job" not in labels:
        return set()
    for keys in (("namespace", "job", "instance"), ("namespace", "job")):
        wanted = {key: labels[key] for key in keys if key in labels}
        found = {
            monitor
            for monitor, targets in scraped.items()
            if any(wanted.items() <= target.items() for target in targets)
        }
        if found:
            return found
    return set()


def lowest(budgets: list[dict[str, Any]]) -> dict[str, Any] | None:
    known = [b for b in budgets if b["remaining"] is not None]
    return min(known, key=lambda b: b["remaining"], default=None)


def _slo(
    budgets: list[dict[str, Any]], covers: set[str], labels: dict[str, dict[str, str]]
) -> dict[str, Any]:
    mine = [b for b in budgets if b["namespace"] in covers]
    reason = None
    if not mine:
        reason = "no SLO"
        apps = {labels.get(ns, {}).get(monitors.APP_LABEL) for ns in covers} - {None}
        for budget in budgets:
            # Another environment of the same app has a budget, so its rules exist, and they
            # cover every environment (cluster-wide, by namespace: docs/DESIGN.md, SLO rules):
            # this one just has no requests to count.
            other = labels.get(budget["namespace"], {})
            if other.get(monitors.APP_LABEL) in apps and ENV_LABEL in other:
                reason = TOO_FEW
                break
    return {"budgets": mine, "lowest": lowest(mine), "reason": reason}


async def read(fresh: bool = False) -> dict[str, Any]:
    """The read model; `fresh` first waits for a new read of every source, the monitors' too."""
    if fresh:
        await asyncio.gather(monitors.read(fresh=True), _read())
    model = await monitors.read()
    sources = await _sources()
    data = {source: answer for source, (_, answer) in _last_good.items()}
    kubernetes, targets = monitors.last_good("kubernetes"), monitors.last_good("prometheus")
    return compose(model, sources, data, kubernetes, targets)


def compose(
    model: dict[str, Any],
    sources: dict[str, Any],
    data: dict[str, Any],
    kubernetes: dict[str, Any] | None,
    targets: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """The read model over the monitors' `model`: `data` is what each source last answered
    (one that never has is missing), `kubernetes` and `targets` what the monitors' did."""
    alerts, budgets = data.get("alerts"), data.get("slo")
    # What the monitors' model leaves out: each namespace's labels, each target's labels.
    labels = (kubernetes or {}).get("labels", {})
    scraped: dict[str, list[dict[str, str]]] = {}
    for target in targets or []:
        monitor = "/".join(target["scrapePool"].split("/")[:3])
        scraped.setdefault(monitor, []).append(target["labels"])
    by_job = [_job_monitors(alert, scraped) for alert in alerts or []]

    attached: set[int] = set()
    namespaces = None
    if model["namespaces"] is not None:
        namespaces = []
        for namespace in model["namespaces"]:
            rows = []
            for row in namespace["monitors"]:
                kind = row["kind"]
                monitor = f"{kind[0].lower()}{kind[1:]}/{namespace['name']}/{row['name']}"
                covers = {t["namespace"] for t in scraped.get(monitor, []) if "namespace" in t} or {
                    namespace["name"]
                }
                firing = []
                for i, alert in enumerate(alerts or []):
                    if monitor in by_job[i]:
                        firing.append({**alert, "match": "job"})
                    elif alert["labels"].get("namespace") in covers:
                        firing.append({**alert, "match": "namespace"})
                    else:
                        continue
                    attached.add(i)
                rows.append(
                    {
                        "kind": kind,
                        "name": row["name"],
                        "scrapes": sorted(covers),  # the namespaces its targets are in
                        "alerts": None if alerts is None else firing,
                        "slo": None if budgets is None else _slo(budgets, covers, labels),
                    }
                )
            namespaces.append({"name": namespace["name"], "monitors": rows})

    def count(health: str) -> int | None:
        return None if targets is None else sum(t["health"] == health for t in targets)

    return {
        "sources": {**model["sources"], **sources},
        "summary": {
            "monitors": None if namespaces is None else sum(len(n["monitors"]) for n in namespaces),
            "targets_up": count("up"),
            "targets_down": count("down"),
            "alerts_firing": None if alerts is None else len(alerts),
            "lowest_budget": None if budgets is None else lowest(budgets),
        },
        "namespaces": namespaces,
        "replicas": data.get("replicas"),
        "containers": data.get("containers"),
        "cronjobs": data.get("cronjobs"),  # per namespace with one; None: unknown
        "unattached": None
        if alerts is None or namespaces is None
        else [alert for i, alert in enumerate(alerts) if i not in attached],
    }
