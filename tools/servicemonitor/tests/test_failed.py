"""Each namespace's 5xx answers by route (app/failed.py, PT-394), over answers recorded
from the laptop cluster on 2026-12-28 and cut to two namespaces."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app import failed, monitors


def vector(*series: tuple[dict[str, str], float]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": metric, "value": [0, str(value)]} for metric, value in series],
        },
    }


CREATE = {"namespace": "shortly-prod", "route": "/api/links", "status": "503"}
CODE = {"namespace": "shortly-prod", "route": "/{code}", "status": "500"}
PROD, OPS = {"namespace": "shortly-prod"}, {"namespace": "servicemonitor-ops"}
ANSWERS = {
    failed.FAILED.format("5m"): vector(),
    failed.FAILED.format("15m"): vector((CODE, 1)),
    failed.FAILED.format("1h"): vector((CODE, 1)),
    failed.FAILED.format("24h"): vector((CODE, 1), (CREATE, 7)),
    failed.ALL.format("5m"): vector((PROD, 185), (OPS, 60)),
    failed.ALL.format("15m"): vector((PROD, 555), (OPS, 181)),
    failed.ALL.format("1h"): vector((PROD, 2221), (OPS, 722)),
    failed.ALL.format("24h"): vector((PROD, 53012), (OPS, 7008)),
    failed.OBJECTIVES: vector(({"slo": "redirect-availability"}, 0.999)),
}


class Prometheus:
    def __init__(self) -> None:
        self.answers = dict(ANSWERS)
        self.times: set[str | None] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.times.add(request.url.params.get("time"))
        return httpx.Response(200, json=self.answers[request.url.params["query"]])


@pytest.fixture(autouse=True)
def prometheus(monkeypatch: pytest.MonkeyPatch) -> Prometheus:
    prometheus = Prometheus()
    monkeypatch.setattr(monitors, "transport", httpx.MockTransport(prometheus))
    monkeypatch.setattr(failed, "_cache", None)
    return prometheus


def read(at: datetime | None = None) -> Any:
    return asyncio.run(failed.read(at))


def test_a_namespace_s_failed_requests_are_a_row_per_route_and_status_most_failing_first() -> None:
    assert read()["namespaces"]["shortly-prod"] == {
        "requests": [185, 555, 2221, 53012],
        "rows": [
            {"status": "503", "route": "/api/links", "counts": [0, 0, 0, 7]},
            {"status": "500", "route": "/{code}", "counts": [0, 1, 1, 1]},
        ],
    }


def test_a_namespace_that_answered_every_request_has_its_requests_and_no_row() -> None:
    assert read()["namespaces"]["servicemonitor-ops"] == {
        "requests": [60, 181, 722, 7008],
        "rows": [],
    }


def test_a_namespace_that_exports_no_requests_is_not_there_to_call_it_clean() -> None:
    assert "argocd" not in read()["namespaces"]


def test_only_the_routes_that_failed_most_are_kept(prometheus: Prometheus) -> None:
    many = [({**CODE, "route": f"/r{i}"}, i) for i in range(1, 9)]
    prometheus.answers[failed.FAILED.format("24h")] = vector(*many)
    rows = read()["namespaces"]["shortly-prod"]["rows"]
    assert [row["route"] for row in rows[:2]] == ["/r8", "/r7"]
    assert len(rows) == failed.ROUTES


def test_a_series_without_a_namespace_is_no_namespace_s(prometheus: Prometheus) -> None:
    prometheus.answers[failed.ALL.format("5m")] = vector((PROD, 185), ({}, 9))
    assert set(read()["namespaces"]) == {"shortly-prod", "servicemonitor-ops"}


def test_an_answer_that_is_not_prometheus_s_is_unknown(prometheus: Prometheus) -> None:
    prometheus.answers[failed.OBJECTIVES] = vector(({"job": "no-slo-label"}, 1))
    assert read() is None


def test_each_slo_s_objective_is_read_by_its_name() -> None:
    assert read()["objectives"] == {"redirect-availability": 0.999}


def test_prometheus_not_answering_is_unknown_and_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refuse = httpx.MockTransport(lambda request: httpx.Response(503))
    monkeypatch.setattr(monitors, "transport", refuse)
    assert read() is None
    assert failed._cache is None


def test_an_answer_is_kept_for_its_lifetime(prometheus: Prometheus) -> None:
    read()
    prometheus.answers = {}  # a second read would fail
    assert read()["objectives"] == {"redirect-availability": 0.999}


def test_a_past_moment_is_asked_about_then_and_not_kept(prometheus: Prometheus) -> None:
    at = datetime(2026, 12, 28, 12, tzinfo=UTC)
    assert read(at)["namespaces"]["shortly-prod"]["requests"][0] == 185
    assert prometheus.times == {str(at.timestamp())}
    assert failed._cache is None


def test_the_probes_and_the_scrape_are_no_user_s_requests() -> None:
    """Asked of Prometheus, not filtered here: the windows' totals leave them out too."""
    for query in (failed.FAILED.format("5m"), failed.ALL.format("24h")):
        assert 'route!~"/healthz|/readyz|/metrics"' in query
    assert failed.FAILED.format("1h") == (
        "round(sum by (namespace, route, status) (increase(http_requests_total"
        '{status=~"5..", route!~"/healthz|/readyz|/metrics"}[1h]))) > 0'
    )
    assert failed.ALL.format("1h") == (
        "round(sum by (namespace) (increase(http_requests_total"
        '{route!~"/healthz|/readyz|/metrics"}[1h])))'
    )
