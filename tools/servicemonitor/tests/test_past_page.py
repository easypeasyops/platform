"""The Overview at a past moment, `/?at=` (PT-365), over the same answers as
tests/test_past_sources.py."""

import re
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import changes, history, pages, past, refresh, status
from app.main import app
from tests import test_past_sources, test_status
from tests.test_overview import page, tiles
from tests.test_past_sources import AT, Then
from tests.test_status import Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
then = test_past_sources.then
URL = "/?at=2026-11-16T12:00:00Z"


def test_a_past_alert_cleared_since_is_shown_and_the_page_says_when_it_was() -> None:
    text = page(URL)
    assert 'As it was at <time datetime="2026-11-16T12:00:00+00:00" data-day>' in text
    assert "<title>At 2026-11-16T12:00:00+00:00: ServiceMonitors</title>" in text
    assert "KyvernoDown" in text
    assert "alerts 1" in tiles(text)["kyverno"][2]
    assert "KyvernoDown" not in page()


def test_a_past_page_has_nothing_that_is_only_about_now() -> None:
    text = page(URL)
    for now in (
        "setInterval",
        'http-equiv="refresh"',
        "/api/problems",
        " now</b>",
    ):
        assert now in page()
        assert now not in text


def test_a_past_page_lists_every_item_ungrouped_and_says_so() -> None:
    """app/groups.py needs the problems' starts, which are the live page's (PT-363)."""
    text = page(URL)
    assert '<ul class="needs">' in text
    assert 'class="cause"' not in text
    assert "which problems began together" in text


def test_a_moment_without_data_is_unknown_never_healthy(then: Then) -> None:
    then.up = []
    text = page(URL)
    assert {tone for tone, _, _ in tiles(text).values()} == {"unknown"}
    assert "Healthy" not in text
    assert past.NO_DATA in text


def test_a_past_page_can_be_grouped_and_stays_at_its_moment() -> None:
    text = page(URL + "&group=app")
    assert 'aria-label="Kyverno"' in text
    assert "As it was at" in text
    assert '<a href="/?at=2026-11-16T12%3A00%3A00%2B00%3A00&group=status">Status</a>' in text


def test_the_live_page_is_unchanged_after_a_past_one(cluster: Cluster) -> None:
    cluster.targets[0]["health"] = "down"  # a problem since the live page first saw it

    with TestClient(app) as tab:  # one event loop for every load, like the server's

        def live() -> str:
            return re.sub(r"<time.*?</time>", "", tab.get("/").text)

        live()
        assert tab.portal is not None
        tab.portal.call(refresh.settle)  # its lines on what changed are read behind it (PT-432)
        before = live()
        kept = dict(pages._SEEN), dict(changes._cache), history._cache, status._cache
        assert kept[0]
        assert kept[1]
        assert "As it was at" in tab.get(URL).text
        assert (pages._SEEN, changes._cache, history._cache, status._cache) == kept
        assert live() == before


@pytest.mark.parametrize("offset", ["Z", "%2B00:00", "+00:00", "-08:00"])
def test_the_offset_is_read_with_a_plus_sent_as_is(offset: str) -> None:
    at = AT + timedelta(hours=8) if offset == "-08:00" else AT
    text = page(f"/?at=2026-11-16T12:00:00{offset}")
    shown = re.findall(r'As it was at <time datetime="(.*?)"', text)
    assert [datetime.fromisoformat(s) for s in shown] == [at]


@pytest.mark.parametrize(
    "at", ["", "yesterday", "2026-11-16T12:00:00", "2999-01-01T00:00:00Z", "1969-01-01T00:00:00Z"]
)
def test_what_is_no_past_moment_is_refused(at: str) -> None:
    response = TestClient(app).get("/", params={"at": at})
    assert response.status_code == 400
    assert "a past time with its offset" in response.text
