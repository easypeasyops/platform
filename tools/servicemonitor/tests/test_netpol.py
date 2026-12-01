"""The edges the cluster's NetworkPolicies allow (app/netpol.py), over policies shaped like the
laptop cluster's: an app namespace that is default-deny with its chart's allow rules, the
monitoring stack scraping across namespaces, servicemonitor's egress to GitHub, and pods
no policy selects."""

import asyncio
import html
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import netpol
from app.main import app
from tests import test_status
from tests.conftest import Policies

cluster = test_status.cluster  # the monitors' recording behind the page's shell

NAMESPACES = {
    "servicemonitor-ops": {"kubernetes.io/metadata.name": "servicemonitor-ops"},
    "monitoring": {"kubernetes.io/metadata.name": "monitoring"},
    "envoy-gateway-system": {"kubernetes.io/metadata.name": "envoy-gateway-system"},
    "kube-system": {"kubernetes.io/metadata.name": "kube-system"},
}
APP = {"app.kubernetes.io/name": "servicemonitor"}
PROMETHEUS = {"app.kubernetes.io/name": "prometheus"}


def policy(namespace: str, name: str, **spec: Any) -> dict[str, Any]:
    return {"metadata": {"namespace": namespace, "name": name}, "spec": spec}


def ns_is(name: str) -> dict[str, Any]:
    return {"matchLabels": {"kubernetes.io/metadata.name": name}}


DENY = policy("servicemonitor-ops", "default-deny-ingress", podSelector={}, policyTypes=["Ingress"])
SERVICEMONITOR = policy(
    "servicemonitor-ops",
    "servicemonitor",
    podSelector={"matchLabels": APP},
    policyTypes=["Ingress", "Egress"],
    ingress=[
        {
            "from": [
                {"namespaceSelector": ns_is("envoy-gateway-system")},
                {
                    "namespaceSelector": ns_is("monitoring"),
                    "podSelector": {"matchLabels": PROMETHEUS},
                },
            ],
            "ports": [{"protocol": "TCP", "port": 8080}],
        }
    ],
    egress=[
        {"to": [{"namespaceSelector": {}}], "ports": [{"protocol": "UDP", "port": 53}]},
        {
            "to": [{"ipBlock": {"cidr": "185.199.108.0/22"}}],
            "ports": [{"protocol": "TCP", "port": 443}],
        },
    ],
)
PODS = [
    {"namespace": "servicemonitor-ops", "name": "servicemonitor-abc", "labels": APP},
    {"namespace": "servicemonitor-ops", "name": "debug", "labels": {"run": "debug"}},
    {"namespace": "kube-system", "name": "coredns-1", "labels": {"k8s-app": "kube-dns"}},
]


def namespace(view: list[dict[str, Any]], name: str) -> dict[str, Any]:
    (found,) = [ns for ns in view if ns["namespace"] == name]
    return found


def test_a_default_deny_namespace() -> None:
    ns = namespace(netpol.shape([DENY, SERVICEMONITOR], NAMESPACES, PODS), "servicemonitor-ops")
    assert ns["default_deny"] is True
    deny = ns["policies"][0]
    assert (deny["name"], deny["selects"], deny["ingress"], deny["egress"]) == (
        "default-deny-ingress",
        "*",
        [],
        None,
    )
    assert deny["pods"] == ["servicemonitor-abc", "debug"]
    # Without it the namespace lets in whatever the app's own policy doesn't select.
    alone = namespace(netpol.shape([SERVICEMONITOR], NAMESPACES, PODS), "servicemonitor-ops")
    assert alone["default_deny"] is False


def test_an_allow_from_another_namespace() -> None:
    (rule,) = namespace(netpol.shape([SERVICEMONITOR], NAMESPACES, PODS), "servicemonitor-ops")[
        "policies"
    ][0]["ingress"]
    assert rule == {
        "peers": [
            "envoy-gateway-system",
            "monitoring: pods app.kubernetes.io/name=prometheus",
        ],
        "ports": ["TCP 8080"],
    }


def test_egress_to_a_cidr() -> None:
    egress = namespace(netpol.shape([SERVICEMONITOR], NAMESPACES, PODS), "servicemonitor-ops")[
        "policies"
    ][0]["egress"]
    assert egress == [
        {"peers": ["every namespace"], "ports": ["UDP 53"]},
        {"peers": ["185.199.108.0/22"], "ports": ["TCP 443"]},
    ]


def test_a_pod_no_policy_selects_is_open() -> None:
    view = netpol.shape([SERVICEMONITOR], NAMESPACES, PODS)
    ns = namespace(view, "servicemonitor-ops")
    assert (ns["policies"][0]["pods"], ns["open"], ns["tone"]) == (
        ["servicemonitor-abc"],
        ["debug"],
        "warn",
    )
    # A namespace with no policy at all: every pod in it is open.
    assert namespace(view, "kube-system")["open"] == ["coredns-1"]
    # A policy that selects every pod leaves none open.
    assert namespace(netpol.shape([DENY], NAMESPACES, PODS), "servicemonitor-ops")["open"] == []
    # Pods unknown: which are open is unknown, not none.
    assert netpol.shape([DENY], NAMESPACES, None)[0]["open"] is None


@pytest.mark.parametrize(
    ("selector", "labels", "verdict", "text"),
    [
        ({}, {"a": "1"}, True, "*"),
        ({"matchLabels": {"a": "1"}}, {"a": "2"}, False, "a=1"),
        (
            {"matchExpressions": [{"key": "a", "operator": "In", "values": ["1", "2"]}]},
            {"a": "2"},
            True,
            "a in (1,2)",
        ),
        (
            {"matchExpressions": [{"key": "a", "operator": "NotIn", "values": ["1"]}]},
            {"a": "1"},
            False,
            "a notin (1)",
        ),
        (
            {"matchExpressions": [{"key": "a", "operator": "NotIn", "values": ["1"]}]},
            {},
            True,
            "a notin (1)",
        ),
        ({"matchExpressions": [{"key": "a", "operator": "Exists"}]}, {}, False, "a"),
        ({"matchExpressions": [{"key": "a", "operator": "DoesNotExist"}]}, {}, True, "!a"),
    ],
)
def test_selectors(
    selector: dict[str, Any], labels: dict[str, str], verdict: bool, text: str
) -> None:
    assert (netpol.matches(selector, labels), netpol.describe(selector)) == (verdict, text)


def test_peers_and_ports_it_spells_out() -> None:
    p = policy(
        "servicemonitor-ops",
        "other",
        podSelector={},
        ingress=[
            {"ports": [{"port": 8000, "endPort": 8100}, {"port": "http"}]},
            {
                "from": [
                    {"podSelector": {"matchLabels": {"a": "1"}}},
                    {"namespaceSelector": ns_is("gone")},
                ]
            },
            {"from": [{"ipBlock": {"cidr": "10.0.0.0/8", "except": ["10.1.0.0/16"]}}]},
        ],
    )
    (shown,) = namespace(netpol.shape([p], NAMESPACES, PODS), "servicemonitor-ops")["policies"]
    assert shown["egress"] is None  # no policyTypes, no egress rules: Ingress only
    assert shown["ingress"] == [
        {"peers": ["anywhere"], "ports": ["TCP 8000-8100", "TCP http"]},
        {
            "peers": [
                "servicemonitor-ops: pods a=1",
                "no namespace (kubernetes.io/metadata.name=gone)",
            ],
            "ports": ["any port"],
        },
        {"peers": ["10.0.0.0/8 except 10.1.0.0/16"], "ports": ["any port"]},
    ]


def series(pod: dict[str, Any]) -> dict[str, Any]:
    """A pod as kube_pod_labels has it: each label a `label_<key>`, `.` and `/` as `_`."""
    labels = {"label_" + k.replace(".", "_").replace("/", "_"): v for k, v in pod["labels"].items()}
    metric = {"__name__": "kube_pod_labels", "namespace": pod["namespace"], "pod": pod["name"]}
    return {"metric": {**metric, **labels}, "value": [0, "1"]}


@pytest.fixture
def laptop(policies: Policies) -> Policies:
    policies.policies = [DENY, SERVICEMONITOR]
    policies.namespaces = NAMESPACES
    policies.pods = [series(p) for p in PODS]
    return policies


def test_it_reads_the_api_and_prometheus(laptop: Policies) -> None:
    """Pods' labels come from Prometheus with their keys rewritten; selectors still match."""
    view = asyncio.run(netpol.read())
    assert view["errors"] == []
    ns = namespace(view["namespaces"], "servicemonitor-ops")
    assert (ns["default_deny"], ns["policies"][1]["pods"], ns["open"]) == (
        True,
        ["servicemonitor-abc"],
        [],
    )
    assert ns["policies"][1]["ingress"][0]["peers"][1] == (
        "monitoring: pods app.kubernetes.io/name=prometheus"
    )
    assert namespace(view["namespaces"], "kube-system")["open"] == ["coredns-1"]


def test_a_source_that_fails_leaves_its_part_unknown(laptop: Policies) -> None:
    laptop.down = {"pods"}
    view = asyncio.run(netpol.read())
    assert view["errors"] == ["kube_pod_labels: connection refused"]
    assert namespace(view["namespaces"], "servicemonitor-ops")["open"] is None
    laptop.down = {"networkpolicies"}
    view = asyncio.run(netpol.read())
    assert (view["namespaces"], view["errors"]) == (None, ["networkpolicies: connection refused"])
    laptop.down = set()
    assert asyncio.run(netpol.read())["errors"] == []
    laptop.policies = []
    cached = asyncio.run(netpol.read())["namespaces"]  # the full answer, not the empty one
    assert namespace(cached, "servicemonitor-ops")["policies"]


def test_the_graph_tab_shows_them(laptop: Policies) -> None:
    response = TestClient(app).get("/graph")
    assert response.status_code == 200
    text = html.unescape(response.text)
    assert "who may talk to whom, as declared (not observed)" in text
    assert '<details id="policies-servicemonitor-ops">' in text
    assert "default-deny ingress" in text
    assert 'to <span class="mono">185.199.108.0/22</span> on TCP 443' in text
    assert 'no policy selects: <span class="mono">coredns-1</span>' in text
