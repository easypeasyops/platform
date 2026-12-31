"""Each namespace's profile, from Prometheus (PT-401): what the Overview's details say a
namespace is and how it is doing beyond its problems. Its requests a minute now and over the
last day and how fast half and 99% of them were answered; the CPU its containers use beside
what they request; how far it scales and how many pods may be disrupted; its database's
connections and replication lag; when it was created and how many NetworkPolicies it has;
the Argo CD Applications that deploy into it; and the image digests its `app` containers
run. Beside them two facts about the whole cluster: when the first certificate expires and
how full the fullest node's memory is.

The requests are app/failed.py's: the apps' own, without the probes and the scrape. The
rate is the last 5 minutes', the speed the last hour's, so a namespace quiet for a while has
a rate of 0 and still a speed. One that answered no request in the hour has no speed, since
a quantile of nothing is NaN: the page says "no requests" where `half` is missing, never
0 ms. The day's line keeps each step's time: a laptop asleep leaves steps out, and the page
must not draw the rest as one unbroken day. A fact a namespace has no series for is
left out, which the page says as nothing there, not as zero.

Read like app/failed.py: every TTL at most while Prometheus answers and an Overview is open;
a load after a failed read, and every `?at=` load, asks again. 17 instant queries, each
answering for every namespace at once; the day's line is one of them (a subquery of 48
half-hour steps). Every series is one Prometheus already scrapes: no rule and no scrape is added.
"""

import asyncio
import math
import time
from datetime import datetime
from typing import Any

import httpx

from app import failed, refresh, status, upstream

TTL = 60.0
_REQUESTS = f"http_requests_total{{{failed.NOT_A_USER}}}"
_SECONDS = (
    "histogram_quantile({}, sum by (le, namespace) "
    f"(rate(http_request_duration_seconds_bucket{{{{{failed.NOT_A_USER}}}}}[1h])))"
)
NUMBERS = {  # each answers one number per namespace
    "rate": f"sum by (namespace) (rate({_REQUESTS}[5m])) * 60",
    "half": _SECONDS.format(0.5),
    "most": _SECONDS.format(0.99),
    "cpu": 'sum by (namespace) (rate(container_cpu_usage_seconds_total{container!=""}[5m]))',
    # Of the pods that run: a finished Job's pod still has its requests' series.
    "cpu_requested": (
        'sum by (namespace) (kube_pod_container_resource_requests{resource="cpu"} '
        "* on (namespace, pod) group_left () "
        'max by (namespace, pod) (kube_pod_status_phase{phase="Running"} == 1))'
    ),
    "scale_min": "sum by (namespace) (kube_horizontalpodautoscaler_spec_min_replicas)",
    "scale_max": "sum by (namespace) (kube_horizontalpodautoscaler_spec_max_replicas)",
    "disruptions": ("min by (namespace) (kube_poddisruptionbudget_status_pod_disruptions_allowed)"),
    "connections": "sum by (namespace) (cnpg_backends_total)",
    "lag": "max by (namespace) (cnpg_pg_replication_lag)",
    "created": "max by (namespace) (kube_namespace_created)",
    "policies": "count by (namespace) (kube_networkpolicy_created)",
}
LINE = f"(sum by (namespace) (rate({_REQUESTS}[30m])) * 60)[24h:30m]"  # requests a minute
APPLICATIONS = (
    "max by (dest_namespace, name, project, repo, sync_status, health_status) (argocd_app_info)"
)
# kube-state-metrics's `image_id` is the digest the node pulled; `app` is the service chart's
# main container.
IMAGES = 'count by (namespace, image_id) (kube_pod_container_info{container="app", image_id!=""})'
CLUSTER = {
    # A Certificate not issued yet reports 0, as the platform's alert rule knows.
    "certificate": "min(certmanager_certificate_expiration_timestamp_seconds > 0) - time()",
    "memory": "max(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
}

_cache: tuple[float, dict[str, Any]] | None = None


def _number(sample: list[Any]) -> float | None:
    value = float(sample[1])
    return None if math.isnan(value) or math.isinf(value) else value


def shape(
    numbers: dict[str, Any], line: Any, applications: Any, images: Any, cluster: dict[str, Any]
) -> dict[str, Any]:
    """`namespaces`: per namespace any query names, the NUMBERS it has one for, `line` (its
    requests a minute as `[when, how many]` for each step Prometheus has, oldest first),
    `applications` (the Argo CD Applications that deploy into it: name, project, repo, sync
    and health, by name), `images` (the digests its app containers run) and `repositories`
    (where each was pulled from, for those whose id names it). `cluster`:
    CLUSTER's numbers, None where there is no series. The arguments are the queries'
    answers."""
    found: dict[str, dict[str, Any]] = {}

    def namespace(series: dict[str, Any], label: str = "namespace") -> dict[str, Any]:
        # A series without the label is no namespace's: kept apart, never shown.
        return found.setdefault(series["metric"].get(label), {})

    for key, answer in numbers.items():
        for series in answer["result"]:
            value = _number(series["value"])
            if value is not None:
                namespace(series)[key] = value
    for series in line["result"]:
        points = [
            [float(when), value]
            for when, raw in series["values"]
            if (value := _number([when, raw])) is not None
        ]
        if points:
            namespace(series)["line"] = points
    for series in applications["result"]:
        metric = series["metric"]
        namespace(series, "dest_namespace").setdefault("applications", []).append(
            {
                "name": metric.get("name", ""),
                "project": metric.get("project", ""),
                "repo": metric.get("repo", ""),
                "sync": metric.get("sync_status", "Unknown"),
                "health": metric.get("health_status", "Unknown"),
            }
        )
    for series in images["result"]:
        name, _, digest = series["metric"]["image_id"].rpartition("sha256:")
        namespace(series).setdefault("images", []).append("sha256:" + digest[:12])
        if name.endswith("@"):  # registry/path@sha256:…; a bare digest names no registry
            namespace(series).setdefault("repositories", []).append(name[:-1])
    for mine in found.values():  # Prometheus answers in no order
        mine.get("applications", []).sort(key=lambda application: application["name"])
        mine.get("images", []).sort()
        mine.get("repositories", []).sort()
    return {
        "namespaces": {name: mine for name, mine in found.items() if name is not None},
        "cluster": {
            key: next((_number(s["value"]) for s in answer["result"]), None)
            for key, answer in cluster.items()
        },
    }


async def read(at: datetime | None = None) -> dict[str, Any] | None:
    """shape()'s answer, or None: unknown, Prometheus didn't answer. `at`: about that past
    moment (app/past.py), neither from the cache nor into it."""
    if at is not None:
        return await _read(at)
    return await refresh.cached("profile", _cache, TTL, _read)


async def _read(at: datetime | None = None) -> dict[str, Any] | None:
    global _cache
    queries = [*NUMBERS.values(), LINE, APPLICATIONS, IMAGES, *CLUSTER.values()]
    try:
        with upstream.timed("profile"):
            answers = await asyncio.gather(*(status.query(q, at) for q in queries))
        n = len(NUMBERS)
        found = shape(
            dict(zip(NUMBERS, answers[:n], strict=True)),
            answers[n],
            answers[n + 1],
            answers[n + 2],
            dict(zip(CLUSTER, answers[n + 3 :], strict=True)),
        )
    except httpx.HTTPError, ValueError, KeyError:  # no answer, or not Prometheus's
        if at is None:
            _cache = None  # a failure is retried on the next load
        return None
    if at is None:
        _cache = (time.monotonic(), found)
    return found
