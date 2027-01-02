"""Why a namespace's tile has its colour, at the top of its details: what is wrong now and
the condition that makes it so, over tests/test_status.py's recording."""

import json
from typing import Any

import pytest

from app import cronjobs, pages, status
from tests import test_status
from tests.test_containers import answer, argocd
from tests.test_details import tiles
from tests.test_overview import mark, page, rows, text_of
from tests.test_status import FIXTURES, Cluster

cluster = test_status.cluster
healthy = test_status.healthy
# The rule behind the recording's KubeJobFailed, as /api/v1/rules had it on 2027-01-01.
QUERY = (
    'kube_job_failed{condition="true",job="kube-state-metrics"} > 0'
    ' unless on (namespace, job_name) kube_job_owner{namespace="restore-drill"}'
)


def rule(alert: dict[str, Any], query: str = QUERY) -> dict[str, Any]:
    return {"name": alert["labels"]["alertname"], "query": query, "duration": 900} | {
        "alerts": [alert]
    }


def box(text: str, namespace: str) -> str:
    """The reasons' box of a namespace's details, as text."""
    return text_of(
        rows(text)[namespace].split('<div class="reasons">')[1].split('<div class="info">')[0]
    )


def test_a_yellow_tile_for_an_alert_says_the_rule_s_condition_and_its_value(
    cluster: Cluster,
) -> None:
    cluster.budgets[:] = []
    other = {**cluster.alerts[0], "labels": {"alertname": "KubeJobFailed", "namespace": "x"}}
    # Two rules of one name: the condition is the one's that fires this alert.
    cluster.bodies["rules"] = {
        "data": {"groups": [{"rules": [rule(other, "wrong"), rule(cluster.alerts[0])]}]}
    }
    text = page()
    assert mark(text, "aipostit-prod") == ("warn", "Alert")
    said = box(text, "aipostit-prod")
    assert said.startswith("Why it is yellow alerts firing 1 · its state stays Healthy")
    assert "Alert KubeJobFailed is firing" in said
    assert "Job aipostit-prod/aipostit-sync-buffer-29913435 failed to complete." in said
    assert "Yellow while this is true (it fires after 15 min); its value now is 1" in said
    assert 'job="kube-state-metrics"} > 0 unless on (namespace, job_name)' in said
    assert "wrong" not in said
    (alert,) = tiles()["aipostit-prod"]["detail"]["alerts"]
    assert alert["condition"].split("\n")[1].startswith("unless on")  # a part a line


def test_while_the_rules_don_t_answer_the_alert_is_listed_without_its_condition(
    cluster: Cluster,
) -> None:
    cluster.down = {"rules"}
    said = box(page(), "aipostit-prod")
    assert "Alert KubeJobFailed is firing" in said
    assert "The rule's condition is unknown." in said
    assert not status._last_good.keys() ^ {"alerts", *status.PAST}  # the alerts aren't stale


def test_what_is_near_a_limit_says_where_the_limit_is(healthy: Cluster) -> None:
    for series, left in zip(healthy.budgets, ("0.08", "0.5", "0.5", "0.5"), strict=True):
        series["value"][1] = left
    healthy.bodies["containers"] = json.loads((FIXTURES / "containers.json").read_text())
    answer(healthy, "restarts", [])
    answer(healthy, "memory", [argocd(0.95, pod="argocd-redis-0", container="redis")])
    text = page()
    assert "has 8% of its error budget left Yellow when 10% or less is left" in box(
        text, "aipostit-prod"
    )
    assert (
        "Memory at 95% of its limit argocd-redis-0/redis"
        " Yellow when a container uses 90% of its memory limit or more"
    ) in box(text, "argocd")


def test_a_target_that_is_down_is_red_with_its_error(healthy: Cluster) -> None:
    target = next(t for t in healthy.targets if t["labels"]["job"] == "aipostit")
    target |= {"health": "down", "lastError": "connection refused"}
    said = box(page(), "aipostit-prod")
    assert said.startswith("Why it is red alerts firing 0 aipostit: target ")
    assert "is down connection refused Red when a scrape target isn't up" in said


@pytest.mark.parametrize(
    ("state", "what", "when"),
    [
        ("failed", "CronJob sync failed", "its latest Job failed"),
        ("late", "CronJob sync is late", "its last success is older than two of its intervals"),
    ],
)
def test_a_cronjob_says_what_makes_it_late_or_failed(
    monkeypatch: pytest.MonkeyPatch, healthy: Cluster, state: str, what: str, when: str
) -> None:
    job = {"name": "sync", "schedule": "17 * * * *", "last": "5 h ago", "next": "in 9 min"}
    job |= {"state": state, "tone": "down" if state == "failed" else "warn"}
    job["failed"] = "sync-1" if state == "failed" else None  # type: ignore[assignment]
    monkeypatch.setattr(cronjobs, "shape", lambda _: {"argocd": [job]})
    (reason,) = tiles()["argocd"]["detail"]["reasons"]
    assert (reason["what"], reason["when"], reason["tone"]) == (what, when, "warn")
    assert reason["now"] in ("sync-1", "last success 5 h ago, schedule 17 * * * *")


def test_every_coloured_tile_has_a_reason_and_a_green_one_says_nothing_is_wrong(
    cluster: Cluster,
) -> None:
    found = tiles()
    text = page()
    tones = {tile["mark"]["tone"] for tile in found.values()}
    assert {"ok", "warn"} <= tones
    for name, tile in found.items():
        wrong = tile["mark"]["tone"] in ("warn", "down", "fatal")
        assert bool(tile["detail"]["reasons"]) == wrong, name
        if tile["mark"]["tone"] == "ok":
            assert box(text, name).startswith("Why it is green alerts firing 0 Nothing is wrong")


def test_a_short_workload_and_one_with_no_pod_say_so(cluster: Cluster) -> None:
    replicas = cluster.bodies["replicas"]
    for key in ("none", "short"):
        replicas[key]["data"]["result"] = [{"metric": {"namespace": "argocd"}, "value": [0, "1"]}]
    fatal, short = tiles()["argocd"]["detail"]["reasons"]
    assert (fatal["tone"], fatal["what"]) == ("fatal", "1 workload with no pod ready")
    assert short["when"] == "a workload has been short of pods for the whole last minute"


DAY = '(rate1d{slo="a or b"} > 0.03 and rate2h > 0.03 and (rate1d or up) * n >= 5)'
THREE = "(rate3d > 0.01 and rate6h > 0.01)"


@pytest.mark.parametrize(
    ("promql", "value", "kept", "left_out"),
    [
        (f"{DAY} or {THREE}", "0.0135", THREE, 1),  # 0.0135 isn't over 0.03: not the day's
        (f"{DAY} or {THREE}", "0.05", f"{DAY} or {THREE}", 0),  # could be either: both
        (f"{DAY} or {THREE}", None, f"{DAY} or {THREE}", 0),
        (f"{DAY} or {THREE}", "0", f"{DAY} or {THREE}", 0),  # neither fits: nothing is hidden
        ("a > 1 or sum(b) > 9", "5", "a > 1 or sum(b) > 9", 0),  # sum(b) isn't judged
        ("free < 0.1 or free < 0.5", "0.3", "free < 0.5", 1),
        ("vector(1)", "1", "vector(1)", 0),
    ],
)
def test_an_alternative_the_value_rules_out_is_left_out(
    promql: str, value: str | None, kept: str, left_out: int
) -> None:
    text, count = status.condition(promql, value)
    assert (" ".join(text.split()), count) == (kept, left_out)


PODS = {"namespace": "a-prod", "pod": "a-1"}


@pytest.mark.parametrize(
    ("name", "labels", "path", "board"),
    [
        ("NodeClockSkewDetected", PODS, "/d/nodes", "/d/nodes"),  # the rule's own first
        ("X", PODS, "https://elsewhere.test", "/d/6581e46e4e5c7ba40a07646395ef7b23?"),
        (
            "ABurn",
            {"namespace": "a-prod", "slo": "a-get", "severity": "page"},
            None,
            "/d/slo-alert?var-namespace=a-prod&var-slo=a-get&var-severity=page",
        ),
        ("PrometheusBadConfig", PODS, None, "/d/9fa0d141-d019-4ad7-8bc5-42196ee308bd"),
        ("X", {**PODS, "persistentvolumeclaim": "data"}, None, "&var-volume=data"),
        ("X", {"namespace": "a-prod", "deployment": "web"}, None, "&var-workload=web"),
        # kube-state-metrics' own pod, on the series of a Job: not what failed.
        ("KubeJobFailed", {**PODS, "container": "kube-state-metrics"}, None, None),
        ("KubeQuotaExceeded", {"namespace": "a-prod"}, None, None),
    ],
)
def test_an_alert_s_dashboard_is_the_one_that_shows_what_it_is_about(
    name: str, labels: dict[str, str], path: str | None, board: str | None
) -> None:
    found = pages._dashboard({"name": name, "labels": labels, "dashboard_path": path})
    assert (found is None) if board is None else (found or "").startswith(pages.GRAFANA)
    assert (board or "") in (found or "")


def test_what_is_near_a_limit_links_its_dashboard(healthy: Cluster) -> None:
    for series, left in zip(healthy.budgets, ("0.08", "0.5", "0.5", "0.5"), strict=True):
        series["value"][1] = left
    healthy.bodies["containers"] = json.loads((FIXTURES / "containers.json").read_text())
    answer(healthy, "restarts", [])
    answer(healthy, "memory", [argocd(0.95, pod="argocd-redis-0", container="redis")])
    found = tiles()
    (budget,) = found["aipostit-prod"]["detail"]["reasons"]
    assert budget["dashboard"] == f"{pages.GRAFANA}/d/aipostit-slo?var-namespace=aipostit-prod"
    (memory,) = found["argocd"]["detail"]["reasons"]
    assert memory["dashboard"].endswith("?var-namespace=argocd&var-pod=argocd-redis-0")
