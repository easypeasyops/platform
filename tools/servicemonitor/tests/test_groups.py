"""Problems that began together, folded under one cause (app/groups.py), over the peak of
2026-12-21 18:20 PST: tests/fixtures/peak.json is what Prometheus had firing then, and its
own scrapes in the 3 hours before, the laptop's sleeps being the holes. The rest is the
recording (tests/test_status.py): two namespaces whose SLO budget is spent."""

import json
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import components, groups, main, pages
from tests import test_replicas, test_status
from tests.conftest import Scrapes
from tests.test_overview import page, text_of
from tests.test_status import FIXTURES, Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
client = TestClient(main.app)
PEAK = json.loads((FIXTURES / "peak.json").read_text())
AT = datetime.fromtimestamp(PEAK["at"], UTC)
# /api/problems for `peak`, as the code before the groups answered it (PT-363).
BEFORE = json.loads((FIXTURES / "peak_problems.json").read_text())


@pytest.fixture(autouse=True)
def peak(cluster: Cluster, scrapes: Scrapes, monkeypatch: pytest.MonkeyPatch) -> None:
    cluster.alerts[:] = json.loads(json.dumps(PEAK["alerts"]))
    scrapes.times = list(PEAK["scrapes"])
    clock(monkeypatch, AT)
    monkeypatch.setattr(pages, "_SEEN", {})
    monkeypatch.setattr(groups, "STARTED", AT - timedelta(days=1))
    # The recording lacks most components' monitors: a missing one is a reason of its own.
    bare = [{**c, "monitors": []} for c in components.COMPONENTS]
    monkeypatch.setattr(components, "COMPONENTS", bare)
    monkeypatch.setattr(components, "_cache", None)


def clock(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr(main, "datetime", SimpleNamespace(now=lambda tz: now))


def alert(alertname: str, since: datetime, **labels: str) -> dict[str, Any]:
    return {
        "labels": {"alertname": alertname, "severity": "warning", **labels},
        "annotations": {},
        "state": "firing",
        "activeAt": since.isoformat(),
    }


def names(markup: str) -> list[str]:
    return re.findall(r'<li class="(?:down|warn)">.*?<a.*?>(.*?)</a>', markup)


def verdict() -> tuple[dict[str, tuple[str, list[str]]], list[str]]:
    """The groups (cause: what its line says, and what is folded under it), and the items on
    their own."""
    text = page()
    part = text[text.index('<section class="verdict') :].split("</section>")[0]
    causes = {}
    for body in re.findall(r'<details class="cause.*?</details>', part, re.S):
        line = text_of(re.findall(r"<summary>(.*?)</summary>", body, re.S)[0])
        causes[re.findall(r"<b>(.*?)</b>", body)[0]] = (line, names(body))
    return causes, names(re.sub(r'<details class="cause.*?</details>', "", part, flags=re.S))


def test_the_peak_is_one_group_under_the_wake_with_the_rest_beneath_it() -> None:
    causes, apart = verdict()
    assert list(causes) == ["The laptop woke"]
    line, folded = causes["The laptop woke"]
    assert sorted(folded) == [
        "Argo CD",
        "Argo Rollouts",
        "CloudNativePG",
        "External Secrets",
        "Front door",
        "Kyverno",
        "cert-manager",
    ]
    # The first two went in one short wake, the others in the next (UTC).
    assert (
        line == "Alert The laptop woke at 01:48 UTC , 02:03 UTC : 7 lines began with it. Open them"
    )
    # They need you for a spent budget, which no wake explains.
    assert apart == ["aipostit-prod", "aipostit-staging"]
    text = page()
    assert "2 namespaces and 7 platform components need you." in text  # the count is the same
    # Explained too, and on no line of the Overview.
    assert "Began with it, on no line of this page: KubeAPIDown, LogsNotArriving" in text


def test_a_line_with_a_problem_the_wake_does_not_explain_stays_apart(cluster: Cluster) -> None:
    cluster.alerts.append(alert("CertificateNotReady", AT - timedelta(minutes=16), name="tls"))
    causes, apart = verdict()
    assert "cert-manager" in apart
    assert "cert-manager" not in causes["The laptop woke"][1]


def test_a_night_s_sleep_is_a_wake_too(cluster: Cluster, scrapes: Scrapes) -> None:
    """Longer than the 3 hours looked at: they begin with no scrape."""
    woke = AT - timedelta(minutes=12)
    scrapes.times = list(range(int(woke.timestamp()), PEAK["at"], 15))
    cluster.alerts[:] = [alert("ExternalSecretsDown", woke), alert("CertManagerDown", woke)]
    causes, _ = verdict()
    assert sorted(causes["The laptop woke"][1]) == ["External Secrets", "cert-manager"]


def test_naps_do_not_keep_a_problem_under_the_wake_it_began_with(
    cluster: Cluster, scrapes: Scrapes
) -> None:
    """It has failed for 36 minutes awake, though the last wake was 2 minutes ago."""
    end = PEAK["at"]
    scrapes.times = [
        *range(end - 10800, end - 4200, 15),
        *range(end - 3000, end - 960, 15),  # awake for 34 minutes
        *range(end - 120, end, 15),
    ]
    began = AT - timedelta(seconds=3000)
    cluster.alerts[:] = [alert("ExternalSecretsDown", began), alert("CertManagerDown", began)]
    causes, apart = verdict()
    assert causes == {}
    assert {"External Secrets", "cert-manager"} <= set(apart)


def test_the_same_cause_twice_is_two_groups(cluster: Cluster, scrapes: Scrapes) -> None:
    scrapes.times = []
    first, second = AT - timedelta(hours=2), AT - timedelta(minutes=9)
    cluster.alerts[:] = [
        alert("KubeletDown", first),
        alert("ExternalSecretsDown", first),
        alert("CertManagerDown", first),
        alert("KubeNodeNotReady", second),
        alert("ArgoRolloutsControllerDown", second),
        alert("CloudNativePGOperatorDown", second),
    ]
    text = page()
    assert text.count("<b>The node is down</b>") == 2


def test_a_target_first_seen_as_the_app_started_is_not_grouped(
    cluster: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may have been down for days: its `since` is only when this process first saw it."""
    kyverno(cluster)["health"] = "down"
    seen = verdict()[0]["The laptop woke"][1]
    assert "kyverno" in seen
    monkeypatch.setattr(groups, "STARTED", AT - timedelta(minutes=3))
    causes, apart = verdict()
    assert "kyverno" in apart
    assert "Argo CD" in causes["The laptop woke"][1]  # an alert's start is its own


def test_two_unrelated_problems_are_kept_apart(cluster: Cluster, scrapes: Scrapes) -> None:
    end = int(AT.timestamp())
    scrapes.times = list(range(end - 10800, end, 15))  # awake throughout
    cluster.alerts[:] = [
        alert("ExternalSecretsDown", AT - timedelta(hours=2)),
        alert("CertManagerDown", AT - timedelta(minutes=20)),
    ]
    causes, apart = verdict()
    assert causes == {}
    assert {"External Secrets", "cert-manager"} <= set(apart)


def test_a_problem_that_began_long_after_the_wake_stays_apart(cluster: Cluster) -> None:
    late = AT + timedelta(minutes=6)  # from the wake at 18:19:55
    next(a for a in cluster.alerts if a["labels"]["alertname"] == "CertManagerDown")["activeAt"] = (
        late.isoformat()
    )
    assert "cert-manager" in verdict()[1]


def test_what_still_fails_half_an_hour_after_the_wake_is_not_the_wake_s(
    scrapes: Scrapes, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, AT + timedelta(minutes=31))
    scrapes.times += range(PEAK["at"], PEAK["at"] + 31 * 60, 15)
    causes, apart = verdict()
    assert list(causes) == ["The API server is down"]  # KubeAPIDown is firing, for the next cause
    assert {"Argo CD", "Argo Rollouts", "Front door"} <= set(apart)


@pytest.mark.parametrize(
    ("cause", "said", "explained"),
    [
        ("KubeNodeNotReady", "The node", {"cert-manager", "External Secrets"}),
        ("KubeAPIDown", "The API server", {"cert-manager", "External Secrets"}),
    ],
)
def test_a_cause_that_is_an_alert_itself(
    cluster: Cluster, scrapes: Scrapes, cause: str, said: str, explained: set[str]
) -> None:
    scrapes.times = []
    began = AT - timedelta(minutes=20)
    cluster.alerts[:] = [
        alert(cause, began),
        alert("ExternalSecretsDown", began + timedelta(minutes=1)),
        alert("CertManagerDown", began + timedelta(minutes=4)),
        alert("ArgoRolloutsControllerDown", began + timedelta(minutes=9)),
    ]
    causes, apart = verdict()
    ((title, (_, folded)),) = causes.items()
    assert title.startswith(said)
    assert set(folded) == explained
    assert "Argo Rollouts" in apart  # it began 9 minutes later


def test_the_front_door_explains_only_its_own_targets_and_pods() -> None:
    """Prometheus's scrapes go around it, so an app's target down isn't its doing."""

    def problem(kind: str, name: str, namespace: str) -> dict[str, Any]:
        return {
            "id": f"{kind} {name} {namespace}",
            "kind": kind,
            "name": name,
            "namespace": namespace,
            "since": AT.isoformat(),
        }

    problems = [
        problem("alert", "FrontDoorDown", "envoy-gateway-system"),
        problem("target down", "envoy-proxy", "argocd"),
        problem("replicas", "pods", "envoy-gateway-system"),
        problem("target down", "shortly", "shortly-prod"),
    ]
    needs = [
        {"name": p["name"], "tone": "down", "problem_ids": {p["id"]}, "other": False}
        for p in problems
    ]
    folded = groups.fold(needs, problems, [], AT)
    (group,) = folded["groups"]
    assert (group["cause"], group["items"]) == ("The front door is down", needs[:3])
    assert folded["apart"] == needs[3:]


def kyverno(cluster: Cluster) -> dict[str, Any]:
    return next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")


def test_wakes_that_can_t_be_read_group_nothing_under_one_and_say_so(scrapes: Scrapes) -> None:
    scrapes.down = True
    causes, apart = verdict()
    # KubeAPIDown is still there to explain the controllers that went with it.
    assert "The laptop woke" not in causes
    assert "The laptop's wakes are unknown" in page()
    assert "aipostit-prod" in apart


def test_api_problems_is_the_same_list_as_before_the_groups(cluster: Cluster) -> None:
    kyverno(cluster)["health"] = "down"
    test_replicas.answer(cluster, "none", "argocd", 1)
    page()
    response = client.get("/api/problems")
    assert response.status_code == 200
    assert response.json() == BEFORE
