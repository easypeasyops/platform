"""How long a page waits on each source it reads (PT-133): a histogram,
`servicemonitor_upstream_seconds{route, source}`, observed once per read of a source that
goes upstream (a Prometheus query or several, a Kubernetes list, the radar's file). A read
answered from a cache goes nowhere and is not observed, so the histogram is the upstream's
time, not the cache's.

`route` is the page that waited (the same label as `http_request_duration_seconds`), from
the request the Metrics middleware (app/main.py) is serving; `none` outside one.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

import httpx
from prometheus_client import Histogram
from starlette.types import Scope

# The default buckets, as for http_request_duration_seconds: the page's 0.5 s SLO threshold
# is one of their edges.
SECONDS = Histogram(
    "servicemonitor_upstream_seconds",
    "Time a page waits on one read of an upstream source",
    ["route", "source"],
)

# One TLS context for every client: httpx builds a new one for each client by default, and
# loading its CA bundle takes ~2.5 ms of CPU, about 20 times per page load.
TLS = httpx.create_ssl_context()

request: ContextVar[Scope | None] = ContextVar("request", default=None)


def query(promql: str, at: datetime | None = None) -> dict[str, str]:
    """An instant query's parameters: now, or at a past moment (PT-365)."""
    return {"query": promql} | ({} if at is None else {"time": str(at.timestamp())})


@contextmanager
def timed(source: str) -> Iterator[None]:
    """Observes the time its block takes, failed or not, as one read of `source`."""
    start = time.perf_counter()
    try:
        yield
    finally:
        scope = request.get()
        # The router has matched the route by the time a handler reads anything.
        route = getattr(scope.get("route"), "path", "unmatched") if scope else "none"
        SECONDS.labels(route, source).observe(time.perf_counter() - start)
