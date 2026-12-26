"""What a browser's tab shows of the page in the background (PT-366): a title that starts
with how many problems there are, and an icon with a shape per state, over the same
recording as tests/test_overview.py, made healthy but for one thing per test. Its refresh,
and a page that stopped refreshing, are in tests/test_layout.py, in a browser."""

import html
import re
from collections.abc import Iterator
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app import components
from app.main import app
from tests import test_status
from tests.test_status import Cluster

TABS = ["/", "/monitors", "/graph", "/skills", "/learn"]
# What each icon draws, by its outline: colour is never the only sign.
SHAPES = {"ok": "<circle ", "warn": "M16 2 31 29H1z", "down": "<rect ", "unknown": "M16 1 31 16"}
recording = test_status.cluster  # behind both APIs


@pytest.fixture(autouse=True)
def cluster(recording: Cluster, monkeypatch: pytest.MonkeyPatch) -> Iterator[Cluster]:
    """The recording with nothing wrong: no alert, every budget half left, and none of the
    platform components, whose monitors it doesn't have."""
    recording.alerts.clear()
    for series in recording.budgets:
        series["value"][1] = "0.5"
    monkeypatch.setattr(components, "COMPONENTS", [])
    monkeypatch.setattr(components, "_cache", None)
    yield recording


def tab(url: str) -> tuple[str, str]:
    """The page's title, and which state's shape its icon draws."""
    text = TestClient(app).get(url).text
    (title,) = re.findall(r"<title>(.*?)</title>", text)
    (href,) = re.findall(r'<link rel="icon" id="icon" href="data:image/svg\+xml,(.*?)"', text)
    assert "#" not in href  # it would end the URI, and the icon would be blank
    svg = unquote(html.unescape(href))
    (state,) = [state for state, shape in SHAPES.items() if shape in svg]
    return title, state


@pytest.mark.parametrize("url", TABS)
def test_healthy_has_no_number(url: str) -> None:
    assert tab(url) == ("ServiceMonitors", "ok")


@pytest.mark.parametrize("url", TABS)
def test_one_problem_is_counted_and_a_target_down_draws_down(url: str, cluster: Cluster) -> None:
    next(t for t in cluster.targets if t["labels"]["job"] == "aipostit")["health"] = "down"
    assert tab(url) == ("(1) ServiceMonitors", "down")


def test_a_spent_budget_draws_alert(cluster: Cluster) -> None:
    for series in cluster.budgets:
        if series["metric"]["namespace"] == "aipostit-prod":
            series["value"][1] = "0"
    assert tab("/") == ("(1) ServiceMonitors", "warn")


@pytest.mark.parametrize("url", TABS)
@pytest.mark.parametrize("source", ["alerts", "namespaces"])
def test_a_source_that_never_answered_is_unknown_not_healthy(
    url: str, source: str, cluster: Cluster
) -> None:
    cluster.down = {source}
    assert tab(url) == ("(?) ServiceMonitors", "unknown")


def test_a_source_that_stopped_answering_is_unknown_not_healthy(
    cluster: Cluster, uncached: None
) -> None:
    assert tab("/") == ("ServiceMonitors", "ok")
    cluster.down = {"alerts"}  # the page keeps its last answer, and says so in a notice
    assert tab("/") == ("(?) ServiceMonitors", "unknown")
