"""app/past.py: the read models at a past moment (PT-365), over the Overview's recording for
what doesn't change, and `up`, `ALERTS` and `ALERTS_FOR_STATE` as Prometheus answers them:
the recording's own targets, and one alert that has cleared since."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app import monitors, pages, past, status
from tests import test_status
from tests.test_status import Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
AT = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
CLEARED = {"alertname": "KyvernoDown", "namespace": "kyverno", "severity": "warning"}


class Then:
    """Prometheus at AT: a test changes `up` and `alerts` (labels to when it fired)."""

    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        self.up = [({"__name__": "up", **t["labels"]}, "1") for t in cluster.targets]
        self.alerts = [(CLEARED, AT - timedelta(minutes=20))]
        self.down: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("query", "")
        if request.url.params.get("time") is None or query.split("{")[0] not in (
            "up",
            "ALERTS",
            "ALERTS_FOR_STATE",
        ):
            return self.cluster(request)
        if query.split("{")[0] in self.down:
            raise httpx.ConnectError("connection refused")
        series = {
            "up": self.up,
            "ALERTS": [
                ({"__name__": "ALERTS", "alertstate": "firing", **a}, "1") for a, _ in self.alerts
            ],
            "ALERTS_FOR_STATE": [
                ({"__name__": "ALERTS_FOR_STATE", **a}, str(since.timestamp()))
                for a, since in self.alerts
            ],
        }[query.split("{")[0]]
        result = [{"metric": m, "value": [AT.timestamp(), value]} for m, value in series]
        return httpx.Response(200, json={"data": {"result": result}})


@pytest.fixture(autouse=True)
def then(cluster: Cluster, monkeypatch: pytest.MonkeyPatch) -> Iterator[Then]:
    then = Then(cluster)
    monkeypatch.setattr(monitors, "transport", httpx.MockTransport(then))
    yield then


def overview(at: datetime = AT) -> dict[str, Any]:
    return pages.overview(*asyncio.run(past.read(at)), [], at)


def tile(name: str) -> dict[str, Any]:
    (found,) = (t for t in overview()["namespaces"] if t["name"] == name)
    return found  # type: ignore[no-any-return]


def created(cluster: Cluster, name: str, at: datetime) -> None:
    items = [
        i for kind in ("servicemonitors", "podmonitors") for i in cluster.bodies[kind]["items"]
    ]
    (monitor,) = (i for i in items if i["metadata"]["name"] == name)
    monitor["metadata"]["creationTimestamp"] = at.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_an_alert_that_has_cleared_since_is_shown_and_today_s_are_not() -> None:
    _, found = asyncio.run(past.read(AT))
    (alert,) = pages._firing(found) or []
    assert alert["labels"] == CLEARED
    assert alert["active_at"] == "2026-11-16T11:40:00+00:00"
    assert (alert["summary"], alert["runbook_url"]) == (None, None)  # no series has them
    assert tile("kyverno")["cells"]["alerts"] == "1"
    names = {a["name"] for a in pages._firing(asyncio.run(status.read())) or []}
    assert names == {"KubeJobFailed", "PrometheusDuplicateTimestamps"}


def test_a_target_down_then_is_down_wherever_its_pod_was(then: Then) -> None:
    labels, _ = then.up[0]
    assert tile(labels["namespace"])["tone"] != "down"
    then.up[0] = ({**labels, "instance": "10.9.9.9:1", "pod": "gone-since"}, "0")
    assert tile(labels["namespace"])["tone"] == "down"


def test_a_target_of_no_monitor_of_today_is_unclaimed(then: Then) -> None:
    then.up.append(({"job": "removed", "namespace": "gone"}, "1"))
    model, _ = asyncio.run(past.read(AT))
    assert [t["job"] for t in model["unclaimed"]] == ["removed"]


@pytest.mark.parametrize(
    ("existed", "tone"), [(timedelta(days=-1), "down"), (timedelta(days=1), "unknown")]
)
def test_a_monitor_without_targets_then_is_down_only_if_it_was_there(
    cluster: Cluster, then: Then, existed: timedelta, tone: str
) -> None:
    created(cluster, "cloudnative-pg", AT + existed)
    then.up = [u for u in then.up if u[0]["job"] != "cloudnative-pg"]
    assert tile("cnpg-system")["tone"] == tone


def test_a_monitor_without_targets_today_either_is_unknown(cluster: Cluster, then: Then) -> None:
    """Which targets then were its can't be told."""
    created(cluster, "cloudnative-pg", AT - timedelta(days=1))
    cluster.targets = [t for t in cluster.targets if t["labels"]["job"] != "cloudnative-pg"]
    assert tile("cnpg-system")["tone"] == "unknown"


def test_a_moment_without_data_is_unknown_never_healthy(then: Then) -> None:
    then.up = []
    model, found = asyncio.run(past.read(AT))
    assert {s for s, state in found["sources"].items() if state["error"] == past.NO_DATA} == {
        *("prometheus", "alerts", "slo", "replicas", "containers", "cronjobs")
    }
    view = pages.overview(model, found, [], AT)
    assert {t["tone"] for t in view["namespaces"]} == {"unknown"}
    assert view["verdict"]["tone"] == "unknown"


def test_a_query_that_fails_leaves_its_part_unknown(then: Then) -> None:
    then.down = {"ALERTS"}
    assert tile("kyverno")["cells"]["alerts"] == "unknown"
    assert tile("kyverno")["cells"]["targets"] == "3/3 up"


def test_the_live_answers_are_not_touched() -> None:
    async def live_past_live() -> None:
        before = await monitors.read(), await status.read()
        kept = dict(status._last_good), dict(monitors._last_good)
        caches = status._cache, monitors._cache
        await past.read(AT)
        assert (status._last_good, monitors._last_good) == kept
        assert (status._cache, monitors._cache) == caches
        assert before == (await monitors.read(), await status.read())

    asyncio.run(live_past_live())


def test_a_scrape_s_duration_then_is_unknown_not_zero() -> None:
    """Prometheus keeps no scrape's duration (PT-394): a monitor's slowest has none to say."""
    view = pages.overview(*asyncio.run(past.read(AT)), [], AT, past=True)
    slowest = {m["slowest"] for tile in view["namespaces"] for m in tile["detail"]["monitors"]}
    assert slowest == {None}
