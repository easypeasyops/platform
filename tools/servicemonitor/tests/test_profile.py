"""Each namespace's profile (app/profile.py, PT-401), over answers recorded from the laptop
cluster on 2026-12-28 and cut to two namespaces."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app import monitors, profile


def vector(*series: tuple[dict[str, str], float | str]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": metric, "value": [0, str(value)]} for metric, value in series],
        },
    }


def matrix(*series: tuple[dict[str, str], list[float | str]]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {"metric": metric, "values": [[i, str(v)] for i, v in enumerate(values)]}
                for metric, values in series
            ],
        },
    }


PROD, OPS = {"namespace": "shortly-prod"}, {"namespace": "servicemonitor-ops"}
DIGEST = "ghcr.io/easypeasyops/links@sha256:1d973866f3bf0123456789abcdef"
APPLICATION = {
    "dest_namespace": "shortly-prod",
    "name": "shortly-prod",
    "project": "shortly",
    "repo": "oci://ghcr.io/easypeasyops/charts/service",
    "sync_status": "Synced",
    "health_status": "Healthy",
}
ANSWERS = {
    profile.NUMBERS["rate"]: vector((PROD, 0), (OPS, 4.2)),
    profile.NUMBERS["half"]: vector((PROD, "NaN"), (OPS, 0.038)),
    profile.NUMBERS["most"]: vector((PROD, "NaN"), (OPS, 0.703)),
    profile.NUMBERS["cpu"]: vector((PROD, 0.028), (OPS, 0.04)),
    profile.NUMBERS["cpu_requested"]: vector((PROD, 1.16), (OPS, 0.25)),
    profile.NUMBERS["scale_min"]: vector((PROD, 2)),
    profile.NUMBERS["scale_max"]: vector((PROD, 4)),
    profile.NUMBERS["disruptions"]: vector((PROD, 1)),
    profile.NUMBERS["connections"]: vector((PROD, 3)),
    profile.NUMBERS["lag"]: vector((PROD, 0)),
    profile.NUMBERS["created"]: vector((PROD, 1796972152), (OPS, 1796972160)),
    profile.NUMBERS["policies"]: vector((PROD, 4), (OPS, 2)),
    profile.LINE: matrix((PROD, [0, 0]), (OPS, [1.5, "NaN", 4.2])),
    profile.APPLICATIONS: vector((APPLICATION, 1)),
    profile.IMAGES: vector((PROD | {"image_id": DIGEST}, 3)),
    profile.CLUSTER["certificate"]: vector(({}, 6219703)),
    profile.CLUSTER["memory"]: vector(({}, 0.69)),
}


class Prometheus:
    def __init__(self) -> None:
        self.answers = dict(ANSWERS)
        self.times: set[str | None] = set()
        self.asked = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked += 1
        self.times.add(request.url.params.get("time"))
        return httpx.Response(200, json=self.answers[request.url.params["query"]])


@pytest.fixture(autouse=True)
def prometheus(monkeypatch: pytest.MonkeyPatch) -> Prometheus:
    prometheus = Prometheus()
    monkeypatch.setattr(monitors, "transport", httpx.MockTransport(prometheus))
    monkeypatch.setattr(profile, "_cache", None)
    return prometheus


def read(at: datetime | None = None) -> Any:
    return asyncio.run(profile.read(at))


def test_a_namespace_s_profile_has_what_prometheus_knows_of_it() -> None:
    assert read()["namespaces"]["shortly-prod"] == {
        "rate": 0.0,
        "cpu": 0.028,
        "cpu_requested": 1.16,
        "scale_min": 2.0,
        "scale_max": 4.0,
        "disruptions": 1.0,
        "connections": 3.0,
        "lag": 0.0,
        "created": 1796972152.0,
        "policies": 4.0,
        "line": [[0.0, 0.0], [1.0, 0.0]],
        "applications": [
            {
                "name": "shortly-prod",
                "project": "shortly",
                "repo": "oci://ghcr.io/easypeasyops/charts/service",
                "sync": "Synced",
                "health": "Healthy",
            }
        ],
        "images": ["sha256:1d973866f3bf"],
        "repositories": ["ghcr.io/easypeasyops/links"],
    }


def test_a_namespace_with_no_requests_in_the_hour_has_no_speed() -> None:
    mine = read()["namespaces"]["shortly-prod"]
    assert mine["rate"] == 0
    assert "half" not in mine and "most" not in mine  # NaN: never 0 ms


def test_a_namespace_with_requests_has_their_speed_and_the_day_s_line() -> None:
    mine = read()["namespaces"]["servicemonitor-ops"]
    assert (mine["rate"], mine["half"], mine["most"]) == (4.2, 0.038, 0.703)
    # A step with no answer is left out, and the others keep their times to be placed by.
    assert mine["line"] == [[0.0, 1.5], [2.0, 4.2]]


def test_what_a_namespace_has_no_series_for_is_left_out_not_zero() -> None:
    mine = read()["namespaces"]["servicemonitor-ops"]
    assert not {"scale_min", "disruptions", "connections", "applications", "images"} & set(mine)


def test_the_cluster_s_facts_are_numbers_or_unknown(prometheus: Prometheus) -> None:
    prometheus.answers[profile.CLUSTER["certificate"]] = vector()
    assert read()["cluster"] == {"certificate": None, "memory": 0.69}


def test_a_series_without_a_namespace_is_no_namespace_s(prometheus: Prometheus) -> None:
    prometheus.answers[profile.NUMBERS["cpu"]] = vector(({}, 9), (PROD, 0.028))
    assert None not in read()["namespaces"]


def test_it_is_seventeen_queries_and_a_second_load_within_the_ttl_asks_none(
    prometheus: Prometheus,
) -> None:
    read()
    assert prometheus.asked == 17
    read()
    assert prometheus.asked == 17


def test_prometheus_not_answering_is_unknown_and_asked_again(
    monkeypatch: pytest.MonkeyPatch, prometheus: Prometheus
) -> None:
    assert read() is not None
    down = httpx.MockTransport(lambda request: httpx.Response(503))
    monkeypatch.setattr(monitors, "transport", down)
    monkeypatch.setattr(profile, "_cache", None)
    assert read() is None
    assert profile._cache is None  # a failure is retried on the next load
    monkeypatch.setattr(monitors, "transport", httpx.MockTransport(prometheus))
    assert read() is not None


def test_an_answer_that_is_not_prometheus_s_is_unknown(prometheus: Prometheus) -> None:
    prometheus.answers[profile.IMAGES] = vector((PROD, 3))  # no image_id
    assert read() is None


def test_a_past_moment_is_asked_at_that_time_and_not_kept(prometheus: Prometheus) -> None:
    at = datetime(2026, 12, 27, 12, tzinfo=UTC)
    assert read(at) is not None
    assert prometheus.times == {str(at.timestamp())}
    assert profile._cache is None


def test_a_namespace_several_applications_deploy_into_names_each_by_name(
    prometheus: Prometheus,
) -> None:
    second = APPLICATION | {"name": "shortly-db", "sync_status": "OutOfSync"}
    prometheus.answers[profile.APPLICATIONS] = vector((APPLICATION, 1), (second, 1))
    found = read()["namespaces"]["shortly-prod"]["applications"]
    assert [(a["name"], a["sync"]) for a in found] == [
        ("shortly-db", "OutOfSync"),
        ("shortly-prod", "Synced"),
    ]
