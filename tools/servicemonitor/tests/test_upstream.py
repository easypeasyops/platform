"""servicemonitor_upstream_seconds (app/upstream.py): each page's time per upstream source,
over the Monitors tab's recording (tests/test_pages.py) and the Graph tab's
(tests/conftest.py)."""

import asyncio

from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app import monitors
from app.main import app
from tests import test_monitors, test_pages

cluster = test_monitors.cluster  # both APIs, from the recording
quiet = test_pages.quiet  # no alert, no budget
client = TestClient(app)


def _reads(route: str, source: str) -> float:
    labels = {"route": route, "source": source}
    return REGISTRY.get_sample_value("servicemonitor_upstream_seconds_count", labels) or 0.0


def test_a_page_records_each_source_it_reads_by_its_route() -> None:
    sources = ["kubernetes", "prometheus", "alerts", "slo", "replicas", "containers", "graph"]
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
