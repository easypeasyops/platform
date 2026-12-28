"""The Overview at a past moment (PT-365)."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app import components, environments, history, monitors, past, status
from tests import test_status
from tests.conftest import GitHub, Prometheus
from tests.test_status import Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
AT = datetime(2026, 11, 16, 21, 40, 30, tzinfo=UTC)

READS: dict[str, Callable[[datetime | None], Awaitable[Any]]] = {
    "slo": status._budgets,
    "replicas": status._replicas,
    "containers": status._containers,
    "cronjobs": status._cronjobs,
    "components": components.read,
}


def times(cluster: Cluster) -> set[str | None]:
    return {r.url.params.get("time") for r in cluster.requests if r.url.path == "/api/v1/query"}


@pytest.fixture(autouse=True)
def no_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(components, "_cache", None)


@pytest.mark.parametrize("source", READS)
def test_every_instant_query_is_asked_at_the_moment(cluster: Cluster, source: str) -> None:
    asyncio.run(READS[source](AT))
    assert times(cluster) == {str(AT.timestamp())}
    cluster.requests.clear()
    components._cache = None
    asyncio.run(READS[source](None))
    assert times(cluster) == {None}  # now


def test_the_alerts_then_leave_out_the_helpers_and_ask_prometheus_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[httpx.URL] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.url)
        return httpx.Response(200, json={"data": {"result": []}})

    monkeypatch.setattr(monitors, "transport", httpx.MockTransport(answer))
    assert asyncio.run(past._alerts(AT)) == []
    assert {url.path for url in sent} == {"/api/v1/query"}
    firing = 'ALERTS{alertstate="firing", alertname!="Watchdog", severity!="none"}'
    assert firing in [url.params["query"] for url in sent]


def test_the_environments_too(env_prometheus: Prometheus, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return env_prometheus(request)

    monkeypatch.setattr(environments, "transport", httpx.MockTransport(answer))
    asyncio.run(environments.read(AT))
    assert {r.url.params.get("time") for r in sent} == {str(AT.timestamp())}


def test_a_past_answer_is_neither_from_the_cache_nor_into_it(cluster: Cluster) -> None:
    async def live_then_past() -> None:
        now = await components.read(), await environments.read(), await history.read(AT)
        kept = components._cache, environments._cache, history._cache
        assert all(kept)
        cluster.requests.clear()
        await components.read(AT)
        await environments.read(AT)
        await history.read(AT, past=True)
        assert {r.url.path for r in cluster.requests} == {"/api/v1/query", "/api/v1/query_range"}
        assert (components._cache, environments._cache, history._cache) == kept
        assert now == (await components.read(), await environments.read(), await history.read(AT))

    asyncio.run(live_then_past())


def test_the_24_hours_before_a_past_moment_end_at_it(
    merges: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live, the last hour ends when the clock's does: nothing has happened after now."""
    at = AT + timedelta(minutes=1)
    merged = (AT - timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ")
    merges.body["items"] = merges.body["items"][:1]
    merges.body["items"][0]["pull_request"]["merged_at"] = merged

    def answer(request: httpx.Request) -> httpx.Response:
        ends.add(request.url.params["end"])
        up = [int(at.timestamp()), "0"]
        return httpx.Response(200, json={"data": {"result": [{"metric": {}, "values": [up]}]}})

    ends: set[str] = set()
    monkeypatch.setattr(monitors, "transport", httpx.MockTransport(answer))
    rows = asyncio.run(history.read(at, past=True))
    assert ends == {str(int(at.timestamp()))}
    assert merges.requests[0].url.params["q"].endswith("..2026-11-16T21:41:30Z")
    last = next(r for r in rows if r["key"] == "deploys")["cells"][-1]
    assert (last["start"], len(last["merges"])) == ("2026-11-16T20:41:30+00:00", 1)
