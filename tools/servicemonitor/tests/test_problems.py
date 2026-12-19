"""`/api/problems` (PT-226) over the same recordings as the Overview (tests/test_status.py):
two alerts firing (Watchdog left out), every target up, every pod ready, no CronJob. The
other cases are that recording with one thing changed, here."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import pages
from app.main import app
from tests import test_cronjobs, test_replicas, test_status
from tests.test_overview import page
from tests.test_status import FIXTURES, Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
client = TestClient(app)
FIELDS = {
    "id",
    "kind",
    "namespace",
    "name",
    "application",
    "labels",
    "severity",
    "since",
    "runbook",
}


@pytest.fixture(autouse=True)
def first_seen(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    seen: dict[str, str] = {}
    monkeypatch.setattr(pages, "_SEEN", seen)
    yield seen


def problems() -> list[dict[str, Any]]:
    response = client.get("/api/problems")
    assert response.status_code == 200
    found: list[dict[str, Any]] = response.json()
    assert all(set(problem) == FIELDS for problem in found)
    return found


def by_kind(kind: str) -> list[dict[str, Any]]:
    return [p for p in problems() if p["kind"] == kind]


def test_nothing_wrong_is_an_empty_list(cluster: Cluster) -> None:
    cluster.alerts.clear()
    assert problems() == []
    assert "0 problems as JSON" in page()


def test_the_recording_s_alerts_with_when_they_started() -> None:
    assert sorted((p["namespace"], p["name"], p["severity"], p["since"]) for p in problems()) == [
        ("aipostit-prod", "KubeJobFailed", "warning", "2026-11-16T21:35:28+00:00"),
        ("monitoring", "PrometheusDuplicateTimestamps", "warning", "2026-11-16T19:44:03+00:00"),
    ]
    assert {p["kind"] for p in problems()} == {"alert"}
    assert "2 problems as JSON" in page()  # the Overview's list


def test_an_alert_s_runbook_is_its_anchor_in_the_platform_s_runbook(cluster: Cluster) -> None:
    alert = next(a for a in cluster.alerts if a["labels"]["alertname"] == "KubeJobFailed")
    alert["annotations"]["runbook_url"] = (
        "https://github.com/easypeasyops/platform/blob/main/docs/RUNBOOK.md#app-cronjob-and-job-alerts"
    )
    runbooks = {p["name"]: p["runbook"] for p in problems()}
    assert runbooks == {
        "KubeJobFailed": "app-cronjob-and-job-alerts",
        "PrometheusDuplicateTimestamps": None,  # its runbook is upstream's, not the platform's
    }


def test_an_argo_cd_alert_names_its_application(cluster: Cluster) -> None:
    """An Argo CD alert has no namespace; its `name` label is the Application
    (`<app>-<env>`), so the on-call check can find the app's repo (PT-242). `name` stays
    the alertname."""
    cluster.alerts.append(
        {
            "labels": {
                "alertname": "ArgoCDAppUnhealthy",
                "name": "oncall-drill-staging",
                "project": "apps",
                "severity": "ticket",
            },
            "annotations": {"summary": "oncall-drill-staging has been unhealthy for 10 minutes"},
            "state": "firing",
            "activeAt": "2026-12-12T20:00:00Z",
        }
    )
    (argo,) = [p for p in problems() if p["name"] == "ArgoCDAppUnhealthy"]
    assert (argo["kind"], argo["namespace"], argo["application"]) == (
        "alert",
        None,
        "oncall-drill-staging",
    )


def test_an_alert_carries_its_labels_and_the_other_kinds_none(cluster: Cluster) -> None:
    """The on-call check matches an alert's `alone_if` against its labels (PT-323)."""
    cluster.alerts.append(
        {
            "labels": {
                "alertname": "ArgoCDSyncFailed",
                "name": "oncall-drill-staging",
                "project": "apps",
                "severity": "critical",
            },
            "annotations": {},
            "state": "firing",
            "activeAt": "2026-12-12T20:00:00Z",
        }
    )
    next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")["health"] = (
        "down"
    )
    (argo,) = [p for p in problems() if p["name"] == "ArgoCDSyncFailed"]
    assert argo["labels"]["name"] == "oncall-drill-staging"
    assert argo["labels"]["project"] == "apps"
    assert {p["labels"] is None for p in problems() if p["kind"] != "alert"} == {True}


def test_only_an_argo_cd_alert_has_an_application(cluster: Cluster) -> None:
    """Other alerts group by a `name` label too (a Certificate's, an ExternalSecret's, a
    Rollout's): that isn't an Application."""
    cluster.alerts.append(
        {
            "labels": {
                "alertname": "CertificateNotReady",
                "name": "shortly-tls",
                "namespace": "cert-manager",
                "severity": "ticket",
            },
            "annotations": {},
            "state": "firing",
            "activeAt": "2026-12-12T20:00:00Z",
        }
    )
    next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")["health"] = (
        "down"
    )
    assert {p["application"] for p in problems()} == {None}


def test_a_target_down(cluster: Cluster) -> None:
    next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")["health"] = (
        "down"
    )
    (down,) = by_kind("target down")
    assert (down["namespace"], down["name"], down["severity"], down["runbook"]) == (
        "argocd",
        "kyverno",
        "critical",
        None,
    )
    since = datetime.fromisoformat(down["since"])
    assert datetime.now(UTC) - since < timedelta(minutes=1)  # first seen: now


def test_pods_short_or_none_ready(cluster: Cluster, uncached: None) -> None:
    test_replicas.answer(cluster, "ready", "argocd", 4)
    test_replicas.answer(cluster, "short", "argocd", 1)
    (short,) = by_kind("replicas")
    assert (short["namespace"], short["name"], short["severity"]) == ("argocd", "pods", "warning")
    test_replicas.answer(cluster, "none", "argocd", 1)
    (none,) = by_kind("replicas")
    assert none["severity"] == "critical"
    assert none["id"] == short["id"]  # the same problem, worse


def test_a_cronjob_late_or_failed(cluster: Cluster) -> None:
    cluster.bodies["cronjobs"] = json.loads((FIXTURES / "cronjobs.json").read_text())
    test_cronjobs.job(
        cluster, test_cronjobs.CANARY, "canary-manual", test_cronjobs.NOW - 60, failed=True
    )
    assert sorted((p["namespace"], p["name"], p["severity"]) for p in by_kind("CronJob")) == [
        ("aipostit-prod", "aipostit-purge-invites", "warning"),  # late
        ("aipostit-prod", "aipostit-purge-photos", "warning"),
        ("monitoring", "provenance-canary", "critical"),  # failed
    ]


def test_a_cronjob_late_because_the_laptop_slept_is_no_problem(cluster: Cluster) -> None:
    """PT-267: the platform's sleep signal (platform:slept_last_3h, PT-266) is 1: a run
    missed in a sleep is no news, its next run clears it. A failed run still is one."""
    cluster.bodies["cronjobs"] = json.loads((FIXTURES / "cronjobs.json").read_text())
    test_cronjobs.slept(cluster, True)
    test_cronjobs.job(
        cluster, test_cronjobs.CANARY, "canary-manual", test_cronjobs.NOW - 60, failed=True
    )
    assert sorted((p["namespace"], p["name"], p["severity"]) for p in by_kind("CronJob")) == [
        ("monitoring", "provenance-canary", "critical"),  # failed
    ]


def test_a_problem_keeps_its_id_and_since_and_a_resolved_one_is_gone(
    cluster: Cluster, uncached: None
) -> None:
    target = next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")
    target["health"] = "down"
    first = problems()
    assert problems() == first
    target["health"] = "up"
    cluster.alerts[:] = [a for a in cluster.alerts if a["labels"]["alertname"] != "KubeJobFailed"]
    assert [p["name"] for p in problems()] == ["PrometheusDuplicateTimestamps"]
    assert problems()[0]["id"] == next(
        p["id"] for p in first if p["kind"] == "alert" and p["namespace"] == "monitoring"
    )


def test_prometheus_unreachable_is_an_error_not_an_empty_list(cluster: Cluster) -> None:
    cluster.down = {"targets", "alerts", "slo_budget", "replicas", "cronjobs"}
    response = client.get("/api/problems")
    assert response.status_code == 503
    body = response.json()
    assert body["error"] == "a source did not answer: prometheus, alerts, replicas, cronjobs"
    assert body["sources"]["alerts"]["error"] == "connection refused"


def test_a_source_that_starts_failing_is_an_error_too(cluster: Cluster, uncached: None) -> None:
    problems()
    cluster.down = {"alerts"}
    response = client.get("/api/problems")
    assert response.status_code == 503
    assert set(response.json()["sources"]) == {"alerts"}
