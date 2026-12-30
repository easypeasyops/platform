"""Each namespace's failed requests, from Prometheus (PT-394): its 5xx answers by route and
status over four windows ending now, so the Overview's details say which requests fail and
whether they still do. Beside them, all its requests over the same windows, and each SLO's
objective, which the budgets (app/status.py) are counted against.

The requests are the apps' own `http_requests_total` (the service chart's contract: the SLO
rules count the same metric), without the routes no user asks for: the kubelet's probes
(`/healthz`, `/readyz`) and Prometheus's scrape (`/metrics`). The chart's dashboard leaves
out the same three, the apps' SLOs the probes; a pod that isn't ready shows in its
details' pods. A series'
first sample has nothing before it to count from, so a count can be one short for each pod
that started in the window. A namespace whose app doesn't export the metric has no row here,
which the page says as "no request metrics", not as no failures.

Read every TTL at most while Prometheus answers, and only while an Overview is open
(app/refresh.py); a load after a failed read, and every `?at=` load, asks again. Nine instant
queries over the apps' request series: 22 series on the laptop cluster, 2026-12-28.
"""

import asyncio
import time
from datetime import datetime
from typing import Any

import httpx

from app import refresh, status, upstream

TTL = 60.0
WINDOWS = {"5 min": "5m", "15 min": "15m", "1 h": "1h", "24 h": "24h"}  # shortest first
NOT_A_USER = 'route!~"/healthz|/readyz|/metrics"'
FAILED = (
    "round(sum by (namespace, route, status) "
    f'(increase(http_requests_total{{{{status=~"5..", {NOT_A_USER}}}}}[{{}}]))) > 0'
)
ALL = f"round(sum by (namespace) (increase(http_requests_total{{{{{NOT_A_USER}}}}}[{{}}])))"
OBJECTIVES = "slo:objective:ratio"
ROUTES = 5  # a namespace's rows: the routes that failed most in the longest window

_cache: tuple[float, dict[str, Any]] | None = None


def shape(failed: list[Any], every: list[Any], objectives: Any) -> dict[str, Any]:
    """`namespaces`: per namespace that answers requests, `requests` (a count per window)
    and `rows`, each a `status` and `route` with its `counts` per window, the most in the
    longest window first. `objectives`: each SLO's, by its name. The arguments are the
    queries' answers, FAILED's and ALL's a list of one per window."""
    found: dict[str, dict[str, Any]] = {}

    def namespace(series: dict[str, Any]) -> dict[str, Any]:
        # A series scraped without a namespace is no namespace's: kept apart, never shown.
        return found.setdefault(
            series["metric"].get("namespace"), {"requests": [0] * len(WINDOWS), "routes": {}}
        )

    for i, answer in enumerate(every):
        for series in answer["result"]:
            namespace(series)["requests"][i] = int(float(series["value"][1]))
    for i, answer in enumerate(failed):
        for series in answer["result"]:
            key = (series["metric"]["status"], series["metric"].get("route", ""))
            counts = namespace(series)["routes"].setdefault(key, [0] * len(WINDOWS))
            counts[i] = int(float(series["value"][1]))
    return {
        "namespaces": {
            name: {
                "requests": mine["requests"],
                "rows": [
                    {"status": code, "route": route, "counts": counts}
                    for (code, route), counts in sorted(
                        mine["routes"].items(),
                        key=lambda item: ([-n for n in item[1][::-1]], item[0]),
                    )[:ROUTES]
                ],
            }
            for name, mine in found.items()
            if name is not None
        },
        "objectives": {
            series["metric"]["slo"]: float(series["value"][1]) for series in objectives["result"]
        },
    }


async def read(at: datetime | None = None) -> dict[str, Any] | None:
    """shape()'s answer, or None: unknown, Prometheus didn't answer. `at`: about that past
    moment (app/past.py), neither from the cache nor into it."""
    if at is not None:
        return await _read(at)
    return await refresh.cached("failed", _cache, TTL, _read)


async def _read(at: datetime | None = None) -> dict[str, Any] | None:
    global _cache
    queries = [
        *(FAILED.format(window) for window in WINDOWS.values()),
        *(ALL.format(window) for window in WINDOWS.values()),
        OBJECTIVES,
    ]
    try:
        with upstream.timed("failed"):
            answers = await asyncio.gather(*(status.query(q, at) for q in queries))
        n = len(WINDOWS)
        found = shape(answers[:n], answers[n : 2 * n], answers[-1])
    except httpx.HTTPError, ValueError, KeyError:  # no answer, or not Prometheus's
        if at is None:
            _cache = None  # a failure is retried on the next load
        return None
    if at is None:
        _cache = (time.monotonic(), found)
    return found
