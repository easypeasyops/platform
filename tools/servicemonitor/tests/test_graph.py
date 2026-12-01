"""The Graph tab, over Prometheus's answers recorded from the laptop cluster on 2026-11-30
(tests/fixtures/graph.json, served by tests/conftest.py's GraphPrometheus): one kind node
with 54 pods, the front door at 172.19.0.6, seven routes. Each test changes one thing."""

import asyncio
import html
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app import graph
from app.main import app
from tests import test_status
from tests.conftest import GraphPrometheus

cluster = test_status.cluster  # the monitors' recording behind the page's shell
NODE = "shortly-control-plane"


def read() -> dict[str, Any]:
    return asyncio.run(graph.read())


def pods(view: dict[str, Any], namespace: str) -> list[tuple[str, str, str]]:
    return [
        (p["name"], p["workload"], p["state"])
        for node in view["nodes"]
        for ns in node["namespaces"]
        if ns["name"] == namespace
        for p in ns["pods"]
    ]


def test_the_recording() -> None:
    view = read()
    assert view["errors"] == []
    (door,) = view["entry"]["balancers"]
    assert (door["name"], door["address"], door["tone"]) == (
        "envoy-gateway-system/front-door",
        "172.19.0.6",
        "ok",
    )
    assert view["entry"]["laptop"] == [
        "localhost:8080 → :80 (apps)",
        "localhost:8090 → :8081 (tools)",
    ]
    (node,) = view["nodes"]
    assert (node["name"], node["ip"], node["pods"], view["multi_node"]) == (
        NODE,
        "172.19.0.5",
        54,
        False,
    )
    (api,) = view["apiserver"]["instances"]
    assert (api["address"], api["up"]) == ("172.19.0.5:6443", True)
    assert view["apiserver"]["traffic"]["errors"] == "0.0%"
    assert pods(view, "rust-hello-prod") == [
        ("rust-hello-57589f7bdb-wq9tl", "Deployment/rust-hello", "ready"),
        ("rust-hello-57589f7bdb-xn26f", "Deployment/rust-hello", "ready"),
    ]
    # A Job's pod that finished is completed, not "not ready".
    assert {state for _, kind, state in pods(view, "backups") if kind.startswith("Job/")} <= {
        "completed"
    }
    routes = {(r["namespace"], r["name"]): r for ns in view["path"] for r in ns["routes"]}
    assert len(routes) == 7
    assert routes[("servicemonitor-ops", "servicemonitor")]["rate"] == "0.09 req/s"
    assert routes[("monitoring", "grafana")]["errors"] == "0.0%"  # a 5xx class at rate 0
    monitoring = [b for b in view["path"] if b["namespace"] == "monitoring"]
    assert [b["routes"][0]["name"] for b in monitoring] == ["alertmanager", "grafana", "prometheus"]
    # servicemonitor is slow, not failing: no 5xx, but its latency budget is overspent.
    slow = routes[("servicemonitor-ops", "servicemonitor")]
    assert (slow["errors"], slow["p95"], slow["budget"], slow["tone"]) == (
        "0.0%",
        "369 ms",
        "-189%",
        "down",
    )
    grafana = routes[("monitoring", "grafana")]  # no SLO in monitoring
    assert (grafana["p95"], grafana["budget"], grafana["tone"]) == ("0.9 ms", None, "ok")


def test_two_nodes(graph_prometheus: GraphPrometheus) -> None:
    (node,) = graph_prometheus.series("nodes")
    second = {**node, "metric": {**node["metric"], "node": "worker", "internal_ip": "172.19.0.7"}}
    graph_prometheus.series("nodes").append(second)
    moved = next(
        p for p in graph_prometheus.series("pods") if p["metric"]["pod"].startswith("rust-hello-")
    )
    moved["metric"]["node"] = "worker"
    view = read()
    assert [(n["name"], n["pods"]) for n in view["nodes"]] == [(NODE, 53), ("worker", 1)]
    assert view["multi_node"]
    assert " · worker" in page()


def test_a_front_door_with_no_address(graph_prometheus: GraphPrometheus) -> None:
    graph_prometheus.series("balancers").clear()  # kube-state-metrics: no series at all
    (door,) = read()["entry"]["balancers"]
    assert (door["address"], door["tone"]) == (None, "down")
    assert "no address: its load balancer has not given it one" in page()


def test_a_cloud_load_balancer_with_a_hostname(graph_prometheus: GraphPrometheus) -> None:
    (door,) = graph_prometheus.series("balancers")
    door["metric"] = {**door["metric"], "hostname": "a1b2.elb.amazonaws.com"}
    del door["metric"]["ip"]
    for node in graph_prometheus.series("nodes"):
        node["metric"]["provider_id"] = "aws:///us-east-1a/i-0abc"
    view = read()
    assert view["entry"]["balancers"][0]["address"] == "a1b2.elb.amazonaws.com"
    assert view["entry"]["laptop"] == []  # not kind: no laptop forwarders


def test_another_load_balancer_comes_after_the_front_door(
    graph_prometheus: GraphPrometheus,
) -> None:
    (door,) = graph_prometheus.series("balancers")
    other = {**door, "metric": {**door["metric"], "namespace": "aaa", "service": "opened"}}
    graph_prometheus.series("balancers").append(other)
    names = [b["name"] for b in read()["entry"]["balancers"]]
    assert names == ["envoy-gateway-system/front-door", "aaa/opened"]


def test_a_route_with_5xx(graph_prometheus: GraphPrometheus) -> None:
    for s in graph_prometheus.series("routes"):
        if s["metric"] == {
            "envoy_cluster_name": "httproute/monitoring/alertmanager/rule/0",
            "envoy_response_code_class": "5",
        }:
            s["value"][1] = "0.014814705076258695"
    (route,) = (r for ns in read()["path"] for r in ns["routes"] if r["name"] == "alertmanager")
    assert (route["errors"], route["tone"]) == ("50.0%", "warn")


def route(view: dict[str, Any], namespace: str, name: str) -> dict[str, Any]:
    (found,) = (
        r
        for ns in view["path"]
        for r in ns["routes"]
        if (r["namespace"], r["name"]) == (namespace, name)
    )
    return found  # type: ignore[no-any-return]


def test_a_budget_running_low_and_one_with_no_requests(graph_prometheus: GraphPrometheus) -> None:
    low, nan = graph_prometheus.series("budgets")
    low["value"][1] = "0.2"  # availability: 20% left
    nan["value"][1] = "NaN"  # latency: no request in the SLO's window, so no budget
    slow = route(read(), "servicemonitor-ops", "servicemonitor")
    assert (slow["budget"], slow["tone"]) == ("20%", "warn")


def test_a_route_with_no_request_to_measure(graph_prometheus: GraphPrometheus) -> None:
    for s in graph_prometheus.series("latency"):
        if s["metric"]["route"] == "argocd/argocd":
            s["value"][1] = "NaN"
    assert route(read(), "argocd", "argocd")["p95"] is None
    assert (
        "route argocd/argocd (argocd.localhost): 0.02 req/s, 0.0% 5xx, p95 none, "
        "to Service argocd/argocd-server (1 ready pods)"
    ) in page()


def box(view: dict[str, Any], namespace: str, name: str) -> dict[str, Any]:
    (found,) = (
        b for b in view["path"] if (b["namespace"], b["routes"][0]["name"]) == (namespace, name)
    )
    return found  # type: ignore[no-any-return]


def test_each_route_leads_to_its_hostname_service_and_pods() -> None:
    """From the HTTPRoute objects (PT-129), not the route's whole namespace."""
    view = read()
    grafana = box(view, "monitoring", "grafana")
    assert grafana["services"] == ["grafana"]
    assert [p["name"] for p in grafana["pods"]] == ["grafana-79c857b7dd-b7t8f"]
    assert [
        route(view, ns, "rust-hello")["hostnames"]
        for ns in ("rust-hello-prod", "rust-hello-staging")
    ] == [
        ["rust-hello.localhost"],
        ["staging.rust-hello.localhost"],
    ]
    on_routes = {p["name"] for b in view["path"] for p in b["pods"]}
    assert not {p for p in on_routes if p.startswith("chaos-drill-")}  # a Job's pods
    assert "kube-state-metrics-9566db48c-86p7h" not in on_routes  # no route leads there
    text = page()
    assert ">staging.rust-hello.localhost</text>" in text
    assert ">monitoring/grafana</text>" in text


def test_a_route_with_no_traffic(graph_prometheus: GraphPrometheus) -> None:
    """A route Envoy has served nothing through still shows, from its object."""
    routes = graph_prometheus.series("routes")
    routes[:] = [s for s in routes if "/argocd/argocd/" not in s["metric"]["envoy_cluster_name"]]
    argocd = route(read(), "argocd", "argocd")
    assert (argocd["rate"], argocd["errors"], argocd["tone"]) == ("0.00 req/s", "0%", "ok")
    assert argocd["hostnames"] == ["argocd.localhost"]


def test_a_route_with_no_healthy_backend(graph_prometheus: GraphPrometheus) -> None:
    """Envoy has no healthy endpoint for it (0), or no cluster at all (no series): down."""
    healthy = graph_prometheus.series("healthy")
    (grafana,) = (s for s in healthy if s["metric"]["route"] == "monitoring/grafana")
    grafana["value"][1] = "0"
    healthy[:] = [s for s in healthy if s["metric"]["route"] != "argocd/argocd"]
    view = read()
    assert [route(view, *r)["tone"] for r in (("monitoring", "grafana"), ("argocd", "argocd"))] == [
        "down",
        "down",
    ]
    assert route(view, "monitoring", "prometheus")["tone"] == "ok"
    assert "0.0% 5xx, p95 0.9 ms, no healthy backend, to Service monitoring/grafana" in page()


def test_route_objects_not_answering(graph_prometheus: GraphPrometheus) -> None:
    graph_prometheus.down = {"backends", "endpoints", "healthy"}
    view = read()
    grafana = box(view, "monitoring", "grafana")
    assert (grafana["services"], grafana["pods"], grafana["routes"][0]["healthy"]) == (None,) * 3
    assert grafana["routes"][0]["tone"] == "ok"
    assert "to Services unknown (pods unknown)" in page()


def test_latency_and_budgets_not_answering(graph_prometheus: GraphPrometheus) -> None:
    graph_prometheus.down = {"latency", "budgets"}
    view = read()
    slow = route(view, "servicemonitor-ops", "servicemonitor")
    # The 5xx still answer: the route is drawn, its p95 unknown and its tone from 5xx alone.
    assert (slow["p95"], slow["budget"], slow["tone"]) == ("unknown", None, "ok")
    assert view["errors"] == ["latency: connection refused", "budgets: connection refused"]
    assert "0.09 req/s · 0.0% 5xx · p95 unknown" in page()


def test_a_pod_not_ready_and_unknown_readiness(
    graph_prometheus: GraphPrometheus, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready = next(
        s
        for s in graph_prometheus.series("ready")
        if s["metric"]["pod"].startswith("rust-hello-57589f7bdb-wq9tl")
    )
    ready["value"][1] = "0"
    (prod,) = (
        ns for n in read()["nodes"] for ns in n["namespaces"] if ns["name"] == "rust-hello-prod"
    )
    assert prod["tone"] == "warn"
    monkeypatch.setattr(graph, "_cache", None)
    graph_prometheus.down = {"ready"}
    view = read()
    assert {state for _, _, state in pods(view, "rust-hello-prod")} == {"unknown"}
    assert view["errors"] == ["ready: connection refused"]


def memory(view: dict[str, Any]) -> dict[str, Any]:
    (node,) = view["nodes"]
    return node["memory"]  # type: ignore[no-any-return]


def test_a_node_with_room() -> None:
    # The recording matches `kubectl describe node`: memory requests 6034Mi (50%).
    m = memory(read())
    assert (m["used"], m["requested"], m["allocatable"], m["left"]) == (
        "6.8 GiB",
        "5.9 GiB",
        "11.6 GiB",
        "4.9 GiB",
    )
    assert (m["used_pct"], m["requested_pct"], m["tone"], m["why"]) == (58, 51, "ok", "")
    assert (
        "Memory: 6.8 GiB used (58%) · 5.9 GiB requested (51%) · of 11.6 GiB allocatable"
        " · 4.9 GiB left"
    ) in page()


def test_an_overcommitted_node(graph_prometheus: GraphPrometheus) -> None:
    (requested,) = graph_prometheus.series("mem_requested")
    requested["value"][1] = "13000000000"  # more than its 12480258048 bytes allocatable
    m = memory(read())
    assert (m["requested_pct"], m["requested_bar"], m["left"]) == (104, 100, "0.0 GiB")
    assert (m["tone"], m["why"]) == ("warn", "overcommitted: requests above allocatable")
    assert '<span class="pill warn">overcommitted: requests above allocatable</span>' in page()


def test_a_node_nearly_out_of_memory(graph_prometheus: GraphPrometheus) -> None:
    (used,) = graph_prometheus.series("mem_used")
    used["value"][1] = "12000000000"  # 96% of allocatable
    m = memory(read())
    assert (m["used_pct"], m["tone"], m["why"]) == (96, "down", "over 95% used")


def test_memory_usage_not_answering(graph_prometheus: GraphPrometheus) -> None:
    graph_prometheus.down = {"mem_used"}
    view = read()
    m = memory(view)
    assert (m["used"], m["used_pct"], m["left"], m["tone"]) == (None, None, None, "")
    assert (m["requested"], m["allocatable"]) == ("5.9 GiB", "11.6 GiB")  # still known
    assert view["errors"] == ["mem_used: connection refused"]
    assert "Memory: unknown used · 5.9 GiB requested (51%) · of 11.6 GiB allocatable" in page()


def test_prometheus_not_answering(graph_prometheus: GraphPrometheus) -> None:
    graph_prometheus.down = set(graph.QUERIES)
    view = read()
    assert (view["entry"], view["path"], view["nodes"], view["apiserver"]) == (None,) * 4
    assert len(view["errors"]) == len(graph.QUERIES)
    text = page()
    assert "unknown: the load balancers' addresses did not answer" in text
    assert "nodes unknown: Prometheus did not answer" in text


def test_only_a_full_answer_is_cached(graph_prometheus: GraphPrometheus) -> None:
    graph_prometheus.down = {"routes"}
    assert read()["path"] is None
    graph_prometheus.down = set()
    assert read()["path"] is not None  # the failure wasn't cached
    graph_prometheus.down = {"routes"}
    assert read()["path"] is not None  # the full answer was


def page() -> str:
    response = TestClient(app).get("/graph")
    assert response.status_code == 200
    return html.unescape(response.text)


def test_the_page() -> None:
    text = page()
    assert '<a href="/graph" aria-current="page">Graph</a>' in text
    assert "172.19.0.6" in text and "localhost:8090 → :8081 (tools)" in text
    assert f"node {NODE}" in text and "54 pods" in text
    assert "rust-hello-57589f7bdb-wq9tl" in text
    assert (
        "route servicemonitor-ops/servicemonitor (servicemonitor.localhost): 0.09 req/s, "
        "0.0% 5xx, p95 369 ms, -189% of its namespace's error budget left, "
        "to Service servicemonitor-ops/servicemonitor (1 ready pods)"
    ) in text
    assert "budget -189%" in text and "0.09 req/s · 0.0% 5xx · p95 369 ms" in text
    assert '<details id="graph-shortly-control-plane-kyverno">' in text


def test_the_links() -> None:
    """A route opens its SLO dashboard, even with no request in its SLO's window (the front
    door's where it has no SLO rules), and a namespace its last hour of logs in Grafana's
    Explore on VictoriaLogs."""
    text = page()
    grafana = "http://grafana.localhost:8090"
    slo = f"{grafana}/d/rust-hello-slo?var-namespace=rust-hello-prod"
    assert f'<a href="{slo}" tabindex="-1">' in text  # the drawing's route box
    assert f'<a href="{slo}">its dashboard</a>' in text  # the screen reader's list
    assert f'<a href="{grafana}/d/front-door?var-namespace=monitoring" tabindex="-1">' in text
    logs = f"{grafana}/explore?schemaVersion=1&orgId=1&panes=" + quote(
        '{"a":{"datasource":"victorialogs","queries":[{"refId":"A","datasource":'
        '{"type":"victoriametrics-logs-datasource","uid":"victorialogs"},'
        '"expr":"{kubernetes.pod_namespace=~\\"rust-hello-prod\\"}"}],'
        '"range":{"from":"now-1h","to":"now"}}}'
    )
    assert f'<a href="{logs}" tabindex="-1">' in text  # the drawing's namespace box
    assert f'<a href="{logs}">the namespace\'s logs</a>' in text
    assert f'<a class="note" href="{logs}">logs</a>' in text  # the node card's row
