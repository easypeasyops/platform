"""The Overview at a past moment (PT-365), for its `?at=`: what app/monitors.py
and app/status.py answer, asked about then, and the page's view of it (`overview`).

Prometheus answers its queries for any moment it has data of, but not its alerts and
targets APIs. The alerts are its `ALERTS` series, and since when each fired
`ALERTS_FOR_STATE`; no series has their summary or runbook, or says which Alertmanager
inhibited. The targets are `up`: whether
each was scraped, not its last error. `up` doesn't say which monitor a target is of, so it
goes to the monitor whose target has the same job, namespace, port, path and hostname today;
one that matches none is `unclaimed`. A monitor with no target then had none only if it was
there already and has one today, to know its targets by; otherwise they are unknown. The
monitors, the namespaces and their labels are the Kubernetes API's, which has no past:
today's.

A moment Prometheus has no data for is unknown, never quiet: no `up` at all then, and every
query's answer is that error. Of the live answers this reads only today's monitors and
targets, the latter to tell whose each target was; it keeps nothing, and changes none of them.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx

from app import components, environments, failed, groups, history, monitors, pages, profile, status

NO_DATA = "Prometheus has no data for this moment"
# What names a target's endpoint of its monitor, whichever pod it was then.
_ENDPOINT = ("job", "namespace", "endpoint", "metrics_path", "hostname")


class NoData(httpx.HTTPError):
    """No answer about then, as when a source doesn't answer now."""

    def __init__(self) -> None:
        super().__init__(NO_DATA)


def _endpoint(labels: dict[str, str]) -> tuple[str | None, ...]:
    return tuple(labels.get(name) for name in _ENDPOINT)


async def _targets(at: datetime, today: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The targets then, in the shape of Prometheus's targets API."""
    series = (await status.query("up", at))["result"]
    if not series:
        raise NoData
    pools = {_endpoint(target["labels"]): target["scrapePool"] for target in today}
    return [
        {
            "scrapePool": pools.get(_endpoint(s["metric"]), ""),
            "scrapeUrl": s["metric"].get("instance", ""),
            "labels": s["metric"],
            "health": "up" if float(s["value"][1]) == 1 else "down",
            "lastScrape": at.isoformat(),
            "lastScrapeDuration": 0,
            "lastError": "",
        }
        for s in series
    ]


async def _alerts(at: datetime) -> list[dict[str, Any]]:
    """The alerts firing then, in the shape of status's."""

    def labels(series: dict[str, Any]) -> dict[str, str]:
        return {k: v for k, v in series["metric"].items() if k not in ("__name__", "alertstate")}

    found, states = await asyncio.gather(
        status.query(status.FIRING, at), status.query("ALERTS_FOR_STATE", at)
    )
    since = {tuple(sorted(labels(s).items())): float(s["value"][1]) for s in states["result"]}
    return [
        status.alert(
            labels(s),
            datetime.fromtimestamp(
                since.get(tuple(sorted(labels(s).items())), at.timestamp()), UTC
            ).isoformat(),
            {},
        )
        for s in found["result"]
    ]


async def read(at: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    """monitors.read()'s and status.read()'s answers, about `at`."""
    live = await monitors.read()  # for today's monitors, and which target is whose
    kubernetes = monitors.last_good("kubernetes")
    today = monitors.last_good("prometheus") or []
    kept: dict[str, tuple[str, Any]] = {}
    targets_source = await monitors.read_source(kept, "prometheus", lambda: _targets(at, today))
    fetches: dict[str, Callable[[datetime], Awaitable[Any]]] = {"alerts": _alerts, **status.PAST}

    async def fetch(source: str) -> Any:
        if targets_source["error"] == NO_DATA:
            raise NoData
        return await fetches[source](at)

    answers = await asyncio.gather(
        *(monitors.read_source(kept, source, partial(fetch, source)) for source in fetches)
    )
    data = {source: answer for source, (_, answer) in kept.items()}
    model = monitors.join(kubernetes, data.get("prometheus"))
    pools = {"/".join(target["scrapePool"].split("/")[:3]) for target in today}
    for ns in model["namespaces"] or []:
        for m in ns["monitors"]:
            there = m["created"] and datetime.fromisoformat(m["created"]) <= at
            known = f"{m['kind'][0].lower()}{m['kind'][1:]}/{ns['name']}/{m['name']}" in pools
            if not m["targets"] and not (there and known):
                m["targets"] = None
    sources = {"kubernetes": live["sources"]["kubernetes"], "prometheus": targets_source}
    model = {"sources": sources, **model}
    found = status.compose(
        model, dict(zip(fetches, answers, strict=True)), data, kubernetes, data.get("prometheus")
    )
    return model, found


async def overview(at: datetime, group: str = "") -> dict[str, Any]:
    """The Overview's view at `at`, without what only the page as it is now has."""
    model, found = await read(at)
    parts, hours, envs, requests, profiles = await asyncio.gather(
        components.read(at),
        history.read(at, past=True),
        environments.read(at),
        failed.read(at),
        profile.read(at),
    )
    labels = (monitors.last_good("kubernetes") or {}).get("labels")  # today's: none are kept
    if model["sources"]["prometheus"]["error"] == NO_DATA:  # their queries answer no series
        parts = [{**c, "reading": {"text": None, "error": NO_DATA}} for c in parts]
        envs = {"rows": environments.table(labels, None, None), "errors": [NO_DATA]}
        requests = profiles = None
    view = pages.overview(
        model,
        found,
        parts,
        at,
        past=True,
        requests=requests,
        profiles=profiles,
        labels=labels,
        group=group,
    )
    view["folded"] = groups.fold(view["verdict"]["needs"], [], [], at)  # no problems: no group
    return {**view, "at": at.isoformat(), "history": hours, "environments": envs}
