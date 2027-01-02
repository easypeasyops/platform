"""What changed before a problem (app/changes.py), under each item of the Overview that
needs you. The recording (tests/test_status.py) has KubeJobFailed in aipostit-prod since
2026-11-16 21:35:28 UTC; Argo CD's metrics here are scraped every 30 s in the day before it,
and tests/fixtures/merges.json has a PR merged at 20:10 and one at 19:40."""

import asyncio
import html
import re
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import changes, refresh
from app.main import app
from tests import test_status
from tests.conftest import ArgoCD, GitHub
from tests.test_overview import text_of
from tests.test_status import Cluster
from tests.test_upstream import _reads

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
SINCE = int(datetime.fromisoformat("2026-11-16T21:35:28+00:00").timestamp())
SYNC = SINCE - 80 * 60  # 20:15:28
APP = ("aipostit-prod", "Succeeded")


@pytest.fixture(autouse=True)
def scraped(argocd: ArgoCD) -> None:
    argocd.applications = {"aipostit-prod": "aipostit-prod"}
    argocd.scrapes = list(range(SINCE - 86400 + 30, SINCE + 3600, 30))


def counted(argocd: ArgoCD, start: int, count: int = 1) -> dict[int, int]:
    """A sync counter that Argo CD's metrics have from `start` on."""
    return {t: count for t in argocd.scrapes if t >= start}


def page() -> str:
    """The Overview once its lines on what changed are read: the load after the first."""
    with TestClient(app) as tab:  # one event loop for both, like the server's
        assert tab.get("/").status_code == 200
        assert tab.portal is not None
        tab.portal.call(refresh.settle)
        return html.unescape(tab.get("/").text)


def needs() -> dict[str, str]:
    """Each item that needs you, by name: what its line on changes says, "" without one."""
    found = {}
    for item in re.findall(r'<li class="(?:down|warn)"><span class="pill.*?</li>', page(), re.S):
        name = re.findall(r"<a.*?>(.*?)</a>", item)[0]
        found[name] = text_of("".join(re.findall(r'<p class="changed">(.*?)</p>', item, re.S)))
    return found


def test_a_sync_before_the_problem_is_named_with_the_prs_merged_just_before_it(
    argocd: ArgoCD,
) -> None:
    argocd.syncs = {APP: counted(argocd, SYNC)}
    line = needs()["aipostit-prod"]
    assert line.startswith("Changed before KubeJobFailed")
    assert "aipostit-prod synced 80 min before it, at 20:15 UTC" in line
    assert "PT-87: a person's merge" in line  # 20:10
    assert "PT-301" not in line  # 19:40, more than 30 minutes before the sync
    assert 'href="https://github.com/easypeasyops/platform/pull/652"' in page()
    assert "caused" not in line


def test_the_last_sync_is_the_one_named_and_a_failed_one_says_so(argocd: ArgoCD) -> None:
    argocd.syncs = {
        APP: counted(argocd, SYNC),
        ("aipostit-prod", "Error"): counted(argocd, SINCE - 600),
    }
    line = needs()["aipostit-prod"]
    assert "aipostit-prod's sync failed 10 min before it" in line
    assert "no pull request merged in the 30 min before that" in line


def test_no_sync_in_the_24_hours_before_says_so(argocd: ArgoCD) -> None:
    # Counted since before those 24 hours: the counter is there, and never moves.
    argocd.syncs = {APP: counted(argocd, 0, count=3)}
    assert needs()["aipostit-prod"].startswith("No change in the 24 h before KubeJobFailed")


def test_a_sync_after_the_problem_started_is_not_named(argocd: ArgoCD) -> None:
    argocd.syncs = {APP: counted(argocd, SINCE + 60)}
    line = needs()["aipostit-prod"]
    assert line.startswith("No change in the 24 h before KubeJobFailed")
    assert "before it, at" not in line


def test_a_wake_is_not_a_sync(argocd: ArgoCD) -> None:
    """The laptop slept for 5 hours: nothing scraped, then the same count as before."""
    argocd.scrapes = [t for t in argocd.scrapes if not SINCE - 28800 < t < SINCE - 10800]
    argocd.syncs = {APP: counted(argocd, 0)}
    line = needs()["aipostit-prod"]
    assert line.startswith("No change in the 24 h before KubeJobFailed")
    assert "Prometheus has data for only 19 of those hours" in line


def test_another_namespace_s_sync_is_not_named(argocd: ArgoCD) -> None:
    argocd.applications["gateway"] = "gateway"
    argocd.syncs = {("gateway", "Succeeded"): counted(argocd, SYNC)}
    assert needs()["aipostit-prod"].startswith("No change")


def test_only_an_item_with_an_alert_gets_the_line() -> None:
    """aipostit-staging needs you for its budget alone, which has no start."""
    lines = needs()
    assert lines["aipostit-staging"] == ""
    assert lines["aipostit-prod"] != ""


def test_a_failed_read_leaves_the_line_out_with_a_note_and_the_problem_shows(
    argocd: ArgoCD, merges: GitHub
) -> None:
    argocd.syncs = {APP: counted(argocd, SYNC)}
    argocd.down = True
    line = needs()["aipostit-prod"]
    assert line.startswith("What changed before KubeJobFailed")
    assert "unknown: Prometheus did not answer: connection refused" in line
    argocd.down = False
    changes._cache.clear()
    merges.status = 503
    line = needs()["aipostit-prod"]
    assert "unknown: GitHub did not say which pull requests merged: Server error '503" in line
    assert "synced" not in line


def test_no_data_or_no_application_is_unknown_never_no_change(argocd: ArgoCD) -> None:
    scrapes, argocd.scrapes = argocd.scrapes, []
    argocd.applications = {}
    assert "Prometheus has no data from Argo CD for the 24 h before it" in needs()["aipostit-prod"]
    changes._cache.clear()
    argocd.scrapes = scrapes
    assert "no Argo CD Application deploys to aipostit-prod" in needs()["aipostit-prod"]


def test_an_argo_cd_alert_s_line_is_its_application_s(cluster: Cluster, argocd: ArgoCD) -> None:
    """It has no namespace: it is on the Argo CD component's line, and names an Application."""
    cluster.alerts.append(
        {
            "labels": {"alertname": "ArgoCDAppUnhealthy", "name": "shortly-prod"},
            "annotations": {},
            "state": "firing",
            "activeAt": "2026-11-16T21:35:28Z",
        }
    )
    argocd.syncs = {("shortly-prod", "Succeeded"): counted(argocd, SYNC)}
    assert "shortly-prod synced 80 min before it" in needs()["Argo CD"]


def test_an_old_problem_s_answer_is_read_once(argocd: ArgoCD, merges: GitHub) -> None:
    argocd.syncs = {APP: counted(argocd, SYNC)}
    page()
    asked = len(argocd.requests)
    assert asked
    page()
    assert len(argocd.requests) == asked


def test_the_page_does_not_wait_for_a_new_problem_s_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """PT-432: it answers while the read is still running, and a later load has the line."""
    done = asyncio.Event()

    async def slow(*key: Any) -> dict[str, Any]:
        await asyncio.wait_for(done.wait(), 5)  # a page that waits fails, not hangs
        return {"syncs": [], "hours": None}

    monkeypatch.setattr(changes, "_changed", slow)
    waited = _reads("/", "changes")
    with TestClient(app) as tab:
        assert tab.portal is not None
        first = tab.get("/")
        assert first.status_code == 200
        assert "KubeJobFailed" in first.text
        assert 'class="changed"' not in first.text
        tab.portal.call(done.set)
        tab.portal.call(refresh.settle)
        assert "No change in the 24 h before KubeJobFailed" in tab.get("/").text
    assert _reads("/", "changes") == waited
