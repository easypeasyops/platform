"""What a namespace's tile opens on the Overview (PT-394), over tests/test_status.py's
recording: the view's part, before any page draws it."""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import httpx

from app import failed, monitors, pages, status
from tests import test_status
from tests.test_status import FIXTURES, Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here


def tiles() -> dict[str, dict[str, Any]]:
    async def read() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        return await monitors.read(), await status.read(), await failed.read()

    model, found, requests = asyncio.run(read())
    view = pages.overview(model, found, [], datetime.now(UTC), requests=requests)
    return {tile["name"]: tile for tile in view["namespaces"]}


def test_a_namespace_s_details_have_the_same_parts_whatever_it_runs() -> None:
    parts = {tuple(tile["detail"]) for tile in tiles().values()}
    assert parts == {("alerts", "work", "budgets", "monitors", "links", "cron", "failed")}
    assert {tuple(tile["detail"]["work"]) for tile in tiles().values()} == {
        ("pods", "restarts", "memory", "closest")
    }


def test_its_alerts_are_the_ones_its_tile_counts_with_their_runbook() -> None:
    tile = tiles()["aipostit-prod"]
    assert tile["cells"]["alerts"] == "1"
    assert tile["detail"]["alerts"] == [
        {
            "name": "KubeJobFailed",
            "severity": "warning",
            "summary": "Job failed to complete.",
            "href": "http://prometheus.localhost:8090/alerts?search=KubeJobFailed",
            "runbook": "https://runbooks.prometheus-operator.dev/runbooks/kubernetes/kubejobfailed",
        }
    ]
    assert tiles()["argocd"]["detail"]["alerts"] == []


def test_every_budget_of_the_namespace_is_listed_and_the_tile_names_the_ones_near_spent(
    cluster: Cluster,
) -> None:
    for series in cluster.budgets:
        if series["metric"]["slo"] == "aipostit-availability":
            series["value"][1] = "0.1"
    fine = {"namespace": "aipostit-prod", "slo": "aipostit-freshness"}
    cluster.budgets.append({"metric": fine, "value": [0, "0.11"]})
    tile = tiles()["aipostit-prod"]
    assert [
        {k: v for k, v in b.items() if k != "objective"} for b in tile["detail"]["budgets"]
    ] == [
        {"name": "aipostit-availability", "left": "10%", "width": 10, "spent": False, "near": True},
        {"name": "aipostit-freshness", "left": "11%", "width": 11, "spent": False, "near": False},
        {"name": "aipostit-latency", "left": "-1501%", "width": 0, "spent": True, "near": True},
    ]
    assert [b["name"] for b in tile["near"]] == ["aipostit-availability", "aipostit-latency"]
    # Another namespace's budget is not this one's.
    assert [b["left"] for b in tiles()["aipostit-staging"]["detail"]["budgets"]] == ["10%", "-769%"]


def test_a_budget_over_too_few_requests_has_no_number_and_is_not_near(cluster: Cluster) -> None:
    for series in cluster.budgets:
        series["value"][1] = "NaN"
    tile = tiles()["aipostit-prod"]
    assert tile["detail"]["budgets"] == [
        {"name": slo, "left": None, "width": 0, "spent": False, "near": False, "objective": None}
        for slo in ("aipostit-availability", "aipostit-latency")
    ]
    assert tile["near"] == []


def test_a_namespace_without_an_slo_has_no_budget_and_none_near() -> None:
    tile = tiles()["argocd"]
    assert (tile["detail"]["budgets"], tile["near"]) == ([], [])


def test_what_prometheus_never_said_is_unknown_not_empty(cluster: Cluster) -> None:
    cluster.down |= {"alerts", "slo_budget", "containers", "cronjobs", "replicas"}
    detail = tiles()["aipostit-prod"]["detail"]
    assert (detail["alerts"], detail["budgets"], detail["cron"]) == (None, None, None)
    assert detail["work"] == {
        "pods": "unknown",
        "restarts": "unknown",
        "memory": "unknown",
        "closest": None,
    }


def test_the_workload_says_its_pods_its_restarts_and_the_container_closest_to_its_limit(
    cluster: Cluster,
) -> None:
    cluster.bodies["containers"] = json.loads((FIXTURES / "containers.json").read_text())
    work = tiles()["aipostit-prod"]["detail"]["work"]
    assert work == {
        "pods": "4/4",
        "restarts": "0 in 1 h",
        "memory": 33,
        "closest": "aipostit-worker-7b8c549f8b-x8qmd/worker",
    }


def test_a_namespace_whose_containers_have_no_memory_limit_says_no_memory() -> None:
    work = tiles()["argocd"]["detail"]["work"]
    assert (work["memory"], work["closest"]) == (None, None)  # nothing to say: not zero


def test_each_monitor_links_to_its_row_and_says_its_slowest_scrape(cluster: Cluster) -> None:
    for target in cluster.targets:
        if target["labels"]["job"] == "aipostit":
            target["lastScrapeDuration"] = 0.0421 if ".32:" in target["scrapeUrl"] else 0.007
    assert tiles()["aipostit-prod"]["detail"]["monitors"] == [
        {
            "name": "aipostit",
            "kind": "ServiceMonitor",
            "href": "/monitors?q=aipostit-prod#ServiceMonitor/aipostit-prod/aipostit",
            "status": "2/2 up",
            "tone": "ok",
            "slowest": "42 ms",
        }
    ]


def test_a_monitor_without_targets_has_no_slowest_scrape(cluster: Cluster) -> None:
    cluster.targets = [t for t in cluster.targets if t["labels"]["job"] != "cloudnative-pg"]
    assert tiles()["cnpg-system"]["detail"]["monitors"][0]["slowest"] is None


def test_the_links_open_the_namespace_s_dashboards_logs_alerts_and_monitors() -> None:
    links = tiles()["aipostit-prod"]["detail"]["links"]
    assert list(links) == [
        "Dashboard",
        "Logs",
        "Logs by level and message",
        "Alerts",
        "Argo CD",
        "All its monitors",
    ]
    assert links["Logs by level and message"] == (
        "http://grafana.localhost:8090/d/logs?var-namespace=aipostit-prod"
    )
    assert links["All its monitors"] == "/monitors?q=aipostit-prod"
    assert "aipostit-prod" in httpx.URL(links["Alerts"]).params["g0.expr"]


def test_a_namespace_with_no_monitor_has_no_argo_cd_link_to_guess() -> None:
    detail = tiles()["deploybot-ops"]["detail"]
    assert "Argo CD" not in detail["links"]
    assert detail["monitors"] == []


def test_an_alert_on_the_front_door_s_job_is_the_front_door_s_as_its_tile_counts(
    cluster: Cluster,
) -> None:
    """Its probes live in argocd (app/places.py): the alert is not argocd's."""
    labels = {"alertname": "TargetDown", "job": "front-door", "namespace": "argocd"}
    cluster.alerts.append({**cluster.alerts[0], "labels": {**labels, "severity": "warning"}})
    found = tiles()
    for name in ("argocd", "envoy-gateway-system"):
        assert len(found[name]["detail"]["alerts"]) == int(found[name]["cells"]["alerts"])
    assert [a["name"] for a in found["envoy-gateway-system"]["detail"]["alerts"]] == ["TargetDown"]


def test_a_monitor_that_only_scrapes_here_does_not_lend_its_argo_cd_application() -> None:
    found = tiles()
    lent = [
        name
        for name, tile in found.items()
        if "Argo CD" in tile["detail"]["links"]
        and not any(m["href"].split("/")[-2] == name for m in tile["detail"]["monitors"])
    ]
    assert lent == []


def answer(*series: tuple[dict[str, str], float]) -> dict[str, Any]:
    result = [{"metric": metric, "value": [0, str(value)]} for metric, value in series]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def test_a_namespace_s_failed_requests_come_with_their_windows(cluster: Cluster) -> None:
    """Every query of app/failed.py gets the one answer: enough to tell whose it is."""
    code = {"namespace": "aipostit-prod", "route": "/{code}", "status": "500", "slo": "x"}
    cluster.bodies["failed"] = answer((code, 3))
    assert tiles()["aipostit-prod"]["detail"]["failed"] == {
        "windows": ["5 min", "15 min", "1 h", "24 h"],
        "requests": [3, 3, 3, 3],
        "rows": [{"status": "500", "route": "/{code}", "counts": [3, 3, 3, 3]}],
    }


def test_a_namespace_that_exports_no_requests_says_so_and_unknown_is_neither(
    cluster: Cluster,
) -> None:
    assert tiles()["argocd"]["detail"]["failed"] is False
    cluster.down.add("failed")
    failed._cache = None
    assert tiles()["argocd"]["detail"]["failed"] is None


def test_a_budget_says_its_slo_s_objective_or_none_when_unknown(cluster: Cluster) -> None:
    cluster.bodies["failed"] = answer(
        ({"namespace": "x", "status": "500", "slo": "aipostit-latency"}, 0.995)
    )
    objectives = {b["name"]: b["objective"] for b in tiles()["aipostit-prod"]["detail"]["budgets"]}
    assert objectives == {"aipostit-availability": None, "aipostit-latency": "99.5%"}
