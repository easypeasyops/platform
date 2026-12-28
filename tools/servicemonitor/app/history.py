"""The Overview's last 24 hours: per hour, how many targets were down, how many alerts
were firing and which Applications Argo CD synced, from three Prometheus range queries
with a 1 h step.

Each hour is the worst moment in it (`max_over_time` over a subquery at Prometheus's
evaluation interval), not one sample on the hour: a 20-minute outage between two steps
is in its hour's cell.

`count()` of nothing is nothing, not 0: an hour without a point could be "none down" or
"Prometheus wasn't running" (the laptop asleep, the cluster stopped). `or count(up) * 0`
makes it 0 while anything was scraped in that hour; an hour still without a point is
"no data". The alerts row leaves out Watchdog and severity `none`, like the summary line, but
counts the alerts Alertmanager inhibited: Prometheus doesn't know which those were.

Deploys are Argo CD's syncs, from `argocd_app_sync_total` by `name` and `phase` (it has
no `dest_namespace`). Only syncs that changed something, as far as Prometheus can tell:
the counter doesn't say whether a sync applied anything, and `argocd_app_info` has no
revision to fall back to (Argo CD 3.5), so every sync counts but a dry run. Here that is
every change: each Application syncs automatically, which Argo CD only does when it is
OutOfSync (a new revision, or drift to undo); a sync started by hand with nothing to
apply would still count. An hour's syncs, per series, are its highest value in the hour
less its last before it; a series new in the hour (a restarted controller) counts in
full, where `increase()` would miss its first sync. `count(count_over_time(up[1h])) * 0`
keeps "no deploys" apart from "no data".

Each deploys cell also names the pull requests merged in its hour in any easypeasyops repo
(GitHub's search API, one call), and marks those of the on-call agent (PT-230): their titles
start `oncall: ` (scripts/oncall/brief.md), a person's don't. A merge is what Argo CD then
syncs, usually within minutes, so it is in the same hour or the next. GitHub not answering
leaves the row's syncs as they are, with a note; it is not retried until the next minute.

Cached for a minute: it's history, not live state. A query that fails leaves its row
without cells, with the error: never 24 zeros.
"""

import asyncio
import os
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app import monitors, refresh, status, upstream

HOUR = 3600
HOURS = 24
TTL = 60.0
SCRAPING = "count(up) * 0"  # 0, while Prometheus scrapes anything
ROWS = {
    "down": ("Targets down", ("target down", "targets down"), "count(up == 0)"),
    "alerts": (
        "Alerts firing",
        ("alert firing", "alerts firing"),
        f"count({status.FIRING})",
    ),
}
QUERIES = {key: f"max_over_time(({count} or {SCRAPING})[1h:])" for key, (*_, count) in ROWS.items()}
SYNCS = 'argocd_app_sync_total{dry_run="false"}'
QUERIES["deploys"] = (
    f"sum by (name, phase) (clamp_min(max_over_time({SYNCS}[1h])"
    f" - last_over_time({SYNCS}[1d] offset 1h), 0) or max_over_time({SYNCS}[1h]))"
    " or count(count_over_time(up[1h])) * 0"
)

# The on-call agent's PR title prefix (PT-230; scripts/oncall/brief.md, tests/test_oncall_check.py).
AGENT_PREFIX = "oncall: "
MERGES_URL = os.environ.get("MERGES_URL", "https://api.github.com/search/issues")
MERGES_QUERY = "org:easypeasyops is:pr is:merged merged:{since}..{until}"

transport: httpx.AsyncBaseTransport | None = None  # the tests' stand-in for GitHub
_cache: tuple[float, list[dict[str, Any]]] | None = None


def _iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def _cells(key: str, values: list[list[Any]], end: int) -> list[dict[str, Any]]:
    """24 hours, oldest first. The point at `t` is the hour up to `t`; the last hour is
    the one in progress."""
    found = {int(t): int(float(value)) for t, value in values}
    one, many = ROWS[key][1]
    cells = []
    for hour in range(end - (HOURS - 1) * HOUR, end + 1, HOUR):
        value = found.get(hour)
        if value is None:
            text = "no data: Prometheus wasn't running"
        elif value == 0:
            text = f"no {one}"
        else:
            text = f"up to {value} {one if value == 1 else many}"
        cells.append(
            {
                "start": _iso(hour - HOUR),
                "end": None if hour == end else _iso(hour),  # None: now
                "value": value,
                "level": "none" if value is None else str(min(value, 2)),
                "text": text,
            }
        )
    return cells


async def _merges(end: int) -> dict[int, list[dict[str, Any]]] | str:
    """The 24 hours' merged pull requests by the end of their hour, oldest first, each with
    `title`, `url` and `agent`; or why GitHub didn't say."""
    since, until = (_iso(t).replace("+00:00", "Z") for t in (end - HOURS * HOUR, end))
    params = {"q": MERGES_QUERY.format(since=since, until=until), "per_page": "100"}
    try:
        async with httpx.AsyncClient(timeout=5, transport=transport) as client:
            response = await client.get(MERGES_URL, params=params)
            items = response.raise_for_status().json()["items"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return f"GitHub did not say which pull requests merged: {str(exc) or type(exc).__name__}"
    merges: dict[int, list[dict[str, Any]]] = {}
    for item in sorted(items, key=lambda i: i["pull_request"]["merged_at"]):
        at = datetime.fromisoformat(item["pull_request"]["merged_at"]).timestamp()
        hour = end - max(end - int(at) - 1, 0) // HOUR * HOUR
        merges.setdefault(hour, []).append(
            {
                "title": item["title"],
                "url": item["html_url"],
                "agent": item["title"].startswith(AGENT_PREFIX),
            }
        )
    return merges


def _merged(merges: list[dict[str, Any]]) -> str:
    return "".join(
        f"; merged by {'the on-call agent' if m['agent'] else 'a person'}: {m['title']}"
        for m in merges
    )


def _deploys(
    result: list[dict[str, Any]], end: int, merges: dict[int, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """The deploys row's cells, as `_cells`, each with the hour's `syncs` and `merges`, and
    `agent` when the on-call agent merged one. Level 1: syncs that all succeeded; 2: a
    failed one among them."""
    scraped: set[int] = set()
    syncs: dict[int, list[dict[str, Any]]] = {}
    for series in result:
        labels = series["metric"]
        for t, value in series["values"]:
            if not labels:
                scraped.add(int(t))
            elif count := int(float(value)):  # 0: the counter didn't move in that hour
                sync = {"app": labels["name"], "phase": labels["phase"], "count": count}
                syncs.setdefault(int(t), []).append(sync)
    cells = []
    for hour in range(end - (HOURS - 1) * HOUR, end + 1, HOUR):
        found = sorted(syncs.get(hour, []), key=lambda s: (s["app"], s["phase"]))
        value = sum(s["count"] for s in found) if found or hour in scraped else None
        if value is None:
            text = "no data: Prometheus wasn't running"
        elif value == 0:
            text = "no deploys"
        else:
            text = f"{value} {'sync' if value == 1 else 'syncs'}: " + ", ".join(
                s["app"]
                + (f" ×{s['count']}" if s["count"] > 1 else "")
                + ("" if s["phase"] == "Succeeded" else f" failed ({s['phase']})")
                for s in found
            )
        merged = merges.get(hour, [])
        if value is not None:
            text += _merged(merged)
        failed = any(s["phase"] != "Succeeded" for s in found)
        cells.append(
            {
                "start": _iso(hour - HOUR),
                "end": None if hour == end else _iso(hour),
                "value": value,
                "level": "none" if value is None else "2" if failed else str(min(value, 1)),
                "text": text,
                "syncs": found,
                "merges": merged,
                "agent": any(m["agent"] for m in merged),
            }
        )
    return cells


async def _row(
    client: httpx.AsyncClient,
    key: str,
    end: int,
    merging: asyncio.Task[dict[int, list[dict[str, Any]]] | str],
) -> dict[str, Any]:
    params = {"start": end - (HOURS - 1) * HOUR, "end": end, "step": HOUR}
    name = "Deploys" if key == "deploys" else ROWS[key][0]
    row: dict[str, Any] = {"key": key, "name": name, "cells": None, "error": None}
    try:
        response = await client.get("/api/v1/query_range", params={"query": QUERIES[key], **params})
        result = response.raise_for_status().json()["data"]["result"]
    except httpx.HTTPError as exc:
        row["error"] = str(exc) or type(exc).__name__
        return row
    if key == "deploys":
        merges = await merging
        row["cells"] = _deploys(result, end, merges if isinstance(merges, dict) else {})
        row["merges_error"] = merges if isinstance(merges, str) else None
    else:
        row["cells"] = _cells(key, result[0]["values"] if result else [], end)
    return row


async def read(now: datetime, past: bool = False) -> list[dict[str, Any]]:
    """One row per query: its name, and its cells or why there are none (`error`). `past`:
    `now` is a past moment, and the answer is neither from the cache nor into it."""
    if past:
        return await _read(now, past)
    return await refresh.cached("history", _cache, TTL, lambda: _read(now))


async def _read(now: datetime, past: bool = False) -> list[dict[str, Any]]:
    global _cache
    # The end of the hour in progress; of a past moment's 24 hours, the moment.
    end = int(now.timestamp()) if past else (int(now.timestamp()) // HOUR + 1) * HOUR
    with upstream.timed("history"):
        async with httpx.AsyncClient(
            base_url=monitors.PROMETHEUS_URL, verify=upstream.TLS, transport=monitors.transport
        ) as client:
            merging = asyncio.create_task(_merges(end))  # beside the Prometheus queries
            rows = await asyncio.gather(*(_row(client, key, end, merging) for key in QUERIES))
            await merging  # awaited even when the deploys query failed
    failed = any(row["error"] for row in rows)
    if not past:  # a failure is retried on the next load
        _cache = None if failed else (time.monotonic(), rows)
    return rows
