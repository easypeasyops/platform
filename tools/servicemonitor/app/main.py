"""servicemonitor: the Overview tab (`/`) and the Monitors tab (`/monitors`, and
`/apps/<app>` for one app's monitors), with what the platform's service chart expects of
an app:

* port 8000: the app's routes, `/healthz` (liveness: the process runs) and `/readyz`
  (readiness: it can serve);
* port METRICS_PORT (9100): `/metrics` for Prometheus, on a port of its own so the public
  port carries none of it. `http_requests_total` and `http_request_duration_seconds` are
  the names the platform's SLO rules, canary analysis and dashboard read, and
  `servicemonitor_upstream_seconds`: a page's time per upstream source (app/upstream.py).

`python -m app.main`.
"""

import asyncio
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from prometheus_client import Counter, Histogram, start_http_server
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import (
    changes,
    components,
    environments,
    failed,
    graph,
    groups,
    history,
    monitors,
    netpol,
    pages,
    past,
    profile,
    radar,
    skills,
    status,
    upstream,
)

REQUESTS = Counter("http_requests_total", "Requests served", ["method", "route", "status"])
# The default buckets; an SLO's latency threshold must be one of their edges
# (deploy/prometheus/slos.yaml).
LATENCY = Histogram("http_request_duration_seconds", "Time to answer", ["method", "route"])
# The method label's values (PT-332): any token is a valid HTTP method, so one labelled as sent
# would let a client add series without limit. Anything else is `other`.
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

# No OpenAPI document or docs pages: the routes are pages for people, not an API.
api = FastAPI(title="servicemonitor", openapi_url=None)
# The pages' fonts (IBM Plex, under its OFL: static/fonts/OFL.txt), served from here: no
# request leaves for a font CDN.
api.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


def _moment(at: str, now: datetime) -> datetime:
    """`?at=`: a time with its offset, whose `+` may come as the space it means in a URL."""
    moment = None
    try:
        moment = datetime.fromisoformat(re.sub(r" (?=\d\d:?\d\d$)", "+", at))
    except ValueError:
        pass
    if moment is None or moment.tzinfo is None or not EPOCH <= moment <= now:
        raise HTTPException(400, "at: a past time with its offset, as 2026-12-21T18:20:00-08:00")
    return moment


@api.get("/", response_class=HTMLResponse)
async def overview_tab(request: Request, at: str | None = None, group: str = "") -> HTMLResponse:
    """`at`: the page as it was at that time (app/past.py). `group`: what its tiles are grouped
    by (pages.GROUP_BY); anything else is one list."""
    now = datetime.now(UTC)
    if at is not None:
        view = await past.overview(_moment(at, now), group)
        return templates.TemplateResponse(request, "overview.html", view)
    # The monitors first: the status joins them, and the environments read their namespaces'
    # labels. Then the rest at once, so the page waits on the slowest, not on their sum.
    model = await monitors.read()
    profiles = asyncio.create_task(profile.read())  # a seventh: gather types six
    found, parts, hours, envs, slept, requests = await asyncio.gather(
        status.read(),
        components.read(),
        history.read(now),
        environments.read(),
        groups.sleeps(now),
        failed.read(),
    )
    view = pages.overview(
        model,
        found,
        parts,
        now,
        requests=requests,
        profiles=await profiles,
        labels=(monitors.last_good("kubernetes") or {}).get("labels"),
        group=group,
    )
    view["history"] = hours
    view["environments"] = envs
    await changes.add(view["verdict"]["needs"], view["api_problems"], now)
    view["folded"] = groups.fold(view["verdict"]["needs"], view["api_problems"], slept, now)
    return templates.TemplateResponse(request, "overview.html", view)


@api.get("/monitors", response_class=HTMLResponse)
@api.get("/apps/{app}", response_class=HTMLResponse)
async def monitors_tab(
    request: Request, q: str = "", show: str = "all", app: str | None = None
) -> HTMLResponse:
    """`q` filters by app, namespace or monitor name; `show` is all, problems, apps or
    platform. Both are in the URL, so a filtered page can be shared."""
    model = await monitors.read()  # first: the status joins it
    found, parts = await asyncio.gather(status.read(), components.read())
    now = datetime.now(UTC)
    view = pages.view(model, found, request.url.path, q, show, app, now)
    view["verdict"] = pages.verdict(model, found, parts, now)
    return templates.TemplateResponse(request, "monitors.html", view)


@api.get("/graph", response_class=HTMLResponse)
async def graph_tab(request: Request) -> HTMLResponse:
    """The cluster as a graph: its entry point, the request path, the edges its network
    policies allow, its nodes and pods."""
    model = await monitors.read()  # first: the status joins it
    found, parts, drawn, policies = await asyncio.gather(
        status.read(), components.read(), graph.read(), netpol.read()
    )
    now = datetime.now(UTC)
    view = pages.graph(model, found, now)
    view["verdict"] = pages.verdict(model, found, parts, now)
    view["graph"] = drawn
    view["netpol"] = policies
    return templates.TemplateResponse(request, "graph.html", view)


@api.get("/skills", response_class=HTMLResponse)
async def skills_tab(request: Request) -> HTMLResponse:
    """The platform's skills, each in its stage of the work, with what starts it."""
    model = await monitors.read()  # first: the status joins it
    found, parts, catalog = await asyncio.gather(status.read(), components.read(), skills.read())
    now = datetime.now(UTC)
    view = pages.skills(model, found, now)
    view["verdict"] = pages.verdict(model, found, parts, now)
    view["catalog"] = catalog
    return templates.TemplateResponse(request, "skills.html", view)


@api.get("/radar", response_class=HTMLResponse)
async def radar_tab(request: Request) -> HTMLResponse:
    """The Platform Radar: the platform's own scores (docs/radar)."""
    model = await monitors.read()  # first: the status joins it
    found, parts, scores = await asyncio.gather(status.read(), components.read(), radar.read())
    now = datetime.now(UTC)
    view = pages.radar(model, found, now)
    view["verdict"] = pages.verdict(model, found, parts, now)
    view["radar"] = scores
    return templates.TemplateResponse(request, "radar.html", view)


@api.get("/learn", response_class=HTMLResponse)
async def learn_tab(request: Request) -> HTMLResponse:
    """A deploy from push to pods, animated one stage at a time (PT-218). Fixed text: only
    the page's shell reads the cluster."""
    model = await monitors.read()  # first: the status joins it
    found, parts = await asyncio.gather(status.read(), components.read())
    now = datetime.now(UTC)
    view = pages.learn(model, found, now)
    view["verdict"] = pages.verdict(model, found, parts, now)
    return templates.TemplateResponse(request, "learn.html", view)


@api.get("/api/monitors")
async def api_monitors() -> dict[str, Any]:
    return await monitors.read()


@api.get("/api/status")
async def api_status() -> dict[str, Any]:
    return await status.read()


@api.get("/api/problems", response_model=None)
async def api_problems(response: Response) -> list[dict[str, Any]] | JSONResponse:
    """What is wrong now, the Overview's list (README, `/api/problems`). A 503 when a source
    it needs didn't answer: an empty list would say nothing is wrong.

    Never from the cache (PT-358): the on-call check asks every 5 minutes, so the cached
    answer is its last one's. Nor by the cache's age: the clock it is measured on can stop
    while the laptop sleeps."""
    found = await status.read(fresh=True)
    model = await monitors.read()  # what the status has just read
    if missing := pages.missing(found):
        return JSONResponse(
            status_code=503,
            content={"error": "a source did not answer: " + ", ".join(missing), "sources": missing},
        )
    response.headers["X-Data-As-Of"] = pages.as_of(found)
    return pages.problems(model, found, datetime.now(UTC))


@api.get("/healthz", response_class=PlainTextResponse)
async def healthz() -> str:
    return "ok"


@api.get("/readyz", response_class=PlainTextResponse)
async def readyz() -> str:
    # Answer 503 here while something the app can't serve without (Prometheus, the
    # Kubernetes API) is unreachable: the pod then gets no traffic, and is not restarted.
    return "ok"


class Metrics:
    """Counts and times every request, labelled by route, never by raw path: one series per
    ID or per scanner's guess would grow without bound. A route with a path parameter is
    labelled by its template (`/items/{id}`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500  # what the client sees if the app raises before responding
        start = time.perf_counter()

        async def send_and_note(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        upstream.request.set(scope)  # so a source read for it is labelled by its route
        try:
            await self.app(scope, receive, send_and_note)
        finally:
            # The matched route, which the router leaves in the scope.
            route = getattr(scope.get("route"), "path", "unmatched")
            method = scope["method"] if scope["method"] in METHODS else "other"
            REQUESTS.labels(method, route, str(status)).inc()
            LATENCY.labels(method, route).observe(time.perf_counter() - start)


app = Metrics(api)


def main() -> None:  # pragma: no cover  # scripts/smoke.sh runs it, in the image
    start_http_server(int(os.environ.get("METRICS_PORT", "9100")))
    # The kubelet and the Service reach the pod's IP. uvicorn handles SIGTERM itself: it
    # finishes the requests in hand, then exits 0.
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")  # noqa: S104


if __name__ == "__main__":  # pragma: no cover
    main()
