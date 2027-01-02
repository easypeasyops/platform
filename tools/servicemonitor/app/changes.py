"""What changed before a problem (PT-362): under each item of the Overview that needs you,
the last sync Argo CD made in its namespace in the 24 hours before the problem began, and
the pull requests merged in the MERGED_WITHIN before that sync. A hint, not a cause.

Only an alert has a start of its own (`activeAt`): the other kinds' `since` is when this
process first saw them, and a restart resets it, so an item with none of its alerts firing
gets no line. An item with several has the line of the one that started last: what is new.
A namespace's alerts are those with its `namespace` label. A platform component's are the
ones on its line, and an Argo CD alert's Application is looked up, not a namespace.

A sync is dated from Argo CD's counter as Prometheus scraped it. The counter's series
appear with an Application's first sync since the controller started, so a sync is a value
that differs from the one at the scrape before, or that wasn't there at it. The scrapes are
`up`'s samples, which share their times: a laptop asleep has neither, so its wake, with the
count it left, isn't a sync.

An answer about the past doesn't change, so it is read once; one with an error, or about a
problem younger than SETTLED (GitHub's search can lag a merge), is read again after a
minute. A failed read leaves only a note of what is unknown.
"""

import asyncio
import json
import math
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app import history, monitors, refresh, upstream

DAY = 86400
MERGED_WITHIN = timedelta(minutes=30)
SETTLED = timedelta(minutes=10)
SHOWN = 5  # pull requests named; the rest are counted
SCRAPES = 'up{job="argocd-application-controller-metrics"}[1d]'

transport: httpx.AsyncBaseTransport | None = None  # the tests' stand-in for Prometheus
# By application, namespace and start: when it was read, and the answer.
_cache: dict[tuple[str | None, str | None, str], tuple[float, dict[str, Any]]] = {}


class Unknown(Exception):
    """Why what changed can't be said."""


async def _query(client: httpx.AsyncClient, query: str, at: str) -> list[dict[str, Any]]:
    try:
        response = await client.get("/api/v1/query", params={"query": query, "time": at})
        result: list[dict[str, Any]] = response.raise_for_status().json()["data"]["result"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise Unknown(f"Prometheus did not answer: {str(exc) or type(exc).__name__}") from exc
    return result


def _last_syncs(
    scrapes: list[float], series: list[dict[str, Any]]
) -> tuple[float, list[dict[str, Any]]] | None:
    """The time of the last sync, and which Applications it was of (several can share a
    scrape), each with `failed`. None: no sync."""
    before = dict(zip(scrapes[1:], scrapes, strict=False))  # each scrape's previous one
    syncs: dict[float, list[dict[str, Any]]] = {}
    for one in series:
        values = {t: value for t, value in one["values"]}
        for t, value in values.items():
            if t in before and values.get(before[t]) != value:
                sync = {
                    "app": one["metric"]["name"],
                    "failed": one["metric"]["phase"] != "Succeeded",
                }
                syncs.setdefault(t, []).append(sync)
    return max(syncs.items(), key=lambda s: s[0], default=None)


async def _merged(before: datetime) -> list[dict[str, str]]:
    """The pull requests merged in the MERGED_WITHIN before a sync, newest first."""
    since = before - MERGED_WITHIN
    window = "..".join(t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in (since, before))
    params = {"q": f"org:easypeasyops is:pr is:merged merged:{window}", "per_page": "100"}
    try:
        async with httpx.AsyncClient(timeout=5, transport=history.transport) as client:
            response = await client.get(history.MERGES_URL, params=params)
            items = response.raise_for_status().json()["items"]
        found = [(datetime.fromisoformat(i["pull_request"]["merged_at"]), i) for i in items]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        why = str(exc) or type(exc).__name__
        raise Unknown(f"GitHub did not say which pull requests merged: {why}") from exc
    return [
        {"title": item["title"], "url": item["html_url"]}
        for at, item in sorted(found, key=lambda f: f[0], reverse=True)
        if since <= at <= before
    ]


async def _changed(application: str | None, namespace: str | None, since: str) -> dict[str, Any]:
    async with httpx.AsyncClient(
        base_url=monitors.PROMETHEUS_URL, verify=upstream.TLS, transport=transport
    ) as client:

        async def applications() -> list[str]:
            if application:  # an Argo CD alert's: it has no namespace to ask about
                return [application]
            info = f"argocd_app_info{{dest_namespace={json.dumps(namespace)}}}[1d]"
            found = await _query(client, f"count by (name) (last_over_time({info}))", since)
            return sorted(s["metric"]["name"] for s in found)

        up, names = await asyncio.gather(_query(client, SCRAPES, since), applications())
        scrapes = sorted({t for one in up for t, value in one["values"] if value == "1"})
        if not scrapes:  # first: without them no Application is known either
            raise Unknown("Prometheus has no data from Argo CD for the 24 h before it")
        if not names:
            raise Unknown(f"no Argo CD Application deploys to {namespace}")
        counter = f'argocd_app_sync_total{{dry_run="false", name=~"{"|".join(names)}"}}[1d]'
        series = await _query(client, counter, since)
    last = _last_syncs(scrapes, series)
    if last is None:
        # A scrape counts for a minute at most: the rest is a time nothing was scraped in.
        ends = [*scrapes[1:], datetime.fromisoformat(since).timestamp()]
        covered = sum(min(end - t, 60) for t, end in zip(scrapes, ends, strict=True))
        return {"syncs": [], "hours": None if covered > DAY - 3600 else round(covered / 3600)}
    at = datetime.fromtimestamp(last[0], UTC)
    merged = await _merged(at)
    minutes = int((datetime.fromisoformat(since) - at).total_seconds()) // 60
    return {
        "syncs": last[1],
        "at": at.isoformat(timespec="seconds"),
        "ago": f"{minutes} min" if minutes < 120 else f"{minutes // 60} h",
        "merges": merged[:SHOWN],
        "more": len(merged[SHOWN:]),
    }


async def _read(key: tuple[str | None, str | None, str]) -> None:
    with upstream.timed("changes"):
        try:
            answer = await _changed(*key)
        except Unknown as exc:
            answer = {"error": str(exc)}
    _cache[key] = (time.monotonic(), answer)


def _alert(item: dict[str, Any], problems: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The item's alert that started last, of those that say where they are."""
    alerts = [p for p in problems if p["kind"] == "alert"]
    if item["kind"] == "namespace":
        mine = [p for p in alerts if p["namespace"] == item["name"]]
    else:
        names = {alert["name"] for alert in item["alerts"] or []}
        mine = [p for p in alerts if p["name"] in names and (p["application"] or p["namespace"])]
    return max(mine, key=lambda p: p["since"], default=None)


def add(items: list[dict[str, Any]], problems: list[dict[str, Any]], now: datetime) -> None:
    """Puts `changed` on each of the Overview's items that need you (None: no line), from
    `/api/problems`' list. The page never waits for one (PT-432): a new problem's is read in
    the background, and is there from the next load."""
    alerts = [_alert(item, problems) for item in items]
    keys = [(p["application"], p["namespace"], p["since"]) if p else None for p in alerts]
    for gone in _cache.keys() - set(keys):
        del _cache[gone]

    def answer(key: tuple[str | None, str | None, str]) -> dict[str, Any] | None:
        kept = _cache.get(key)
        settled = now - datetime.fromisoformat(key[2]) > SETTLED
        ttl = math.inf if kept and "error" not in kept[1] and settled else history.TTL
        if kept is None or time.monotonic() - kept[0] >= ttl:
            refresh.start(f"changes {key}", lambda: _read(key))
        return kept and kept[1]

    for item, alert, key in zip(items, alerts, keys, strict=True):
        found = answer(key) if key else None
        item["changed"] = {**found, "alert": alert["name"]} if alert and found else None
