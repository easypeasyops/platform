"""servicemonitor_upstream_seconds (app/upstream.py): each page's time per upstream source,
over the Monitors tab's recording (tests/test_pages.py) and the Graph tab's
(tests/conftest.py)."""

import asyncio
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app import graph, monitors, netpol, refresh, status, upstream
from app.main import app
from tests import test_monitors, test_pages

cluster = test_monitors.cluster  # both APIs, from the recording
quiet = test_pages.quiet  # no alert, no budget
client = TestClient(app)


def _reads(route: str, source: str) -> float:
    labels = {"route": route, "source": source}
    return REGISTRY.get_sample_value("servicemonitor_upstream_seconds_count", labels) or 0.0


def test_a_page_records_each_source_it_reads_by_its_route() -> None:
    sources = [
        *("kubernetes", "prometheus", "alerts", "slo", "replicas", "containers", "graph"),
        "networkpolicies",
    ]
    before = {s: _reads("/graph", s) for s in sources}
    assert client.get("/graph").status_code == 200
    assert {s: _reads("/graph", s) - before[s] for s in sources} == dict.fromkeys(sources, 1)


def test_a_read_from_the_cache_is_not_recorded() -> None:
    client.get("/monitors")
    before = _reads("/monitors", "kubernetes")
    client.get("/monitors")
    assert _reads("/monitors", "kubernetes") == before


def test_a_read_outside_a_request() -> None:
    before = _reads("none", "kubernetes")
    asyncio.run(monitors.read())
    assert _reads("none", "kubernetes") == before + 1


def test_a_failed_read_is_recorded(cluster: test_monitors.Cluster) -> None:
    cluster.down.add("kubernetes")
    before = _reads("none", "kubernetes")
    asyncio.run(monitors.read())
    assert _reads("none", "kubernetes") == before + 1


def test_every_client_shares_one_tls_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client given no context builds its own, loading the CA bundle (~2.5 ms of CPU)."""
    given = []
    init = httpx.AsyncClient.__init__

    def note(self: httpx.AsyncClient, **kwargs: Any) -> None:
        given.append(kwargs.get("verify"))
        init(self, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", note)
    for route in ("/monitors", "/graph"):
        assert client.get(route).status_code == 200
    assert given and all(verify is upstream.TLS for verify in given)


def test_an_expired_source_is_served_at_once_and_read_again_behind_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past its lifetime a page still gets a source's last answer, without waiting; the read
    runs in the background, timed with route `none` (app/refresh.py)."""
    with TestClient(app) as tab:  # one event loop for every request, like the server's
        assert tab.get("/graph").status_code == 200
        for module in (monitors, status, graph, netpol):
            assert module._cache is not None
            monkeypatch.setattr(module, "_cache", (-monitors.TTL, module._cache[1]))
        sources = ("kubernetes", "prometheus", "alerts", "graph", "networkpolicies")
        waited = {s: _reads("/graph", s) for s in sources}
        behind = {s: _reads("none", s) for s in sources}
        assert tab.get("/graph").status_code == 200
        assert {s: _reads("/graph", s) for s in sources} == waited
        assert tab.portal is not None
        tab.portal.call(refresh.settle)
        assert {s: _reads("none", s) - behind[s] for s in sources} == dict.fromkeys(sources, 1)
        assert graph._cache is not None and graph._cache[0] > 0  # the new answer replaced it
