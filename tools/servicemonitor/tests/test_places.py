"""Scrape targets in the namespace they run in (PT-361), over the Overview's recording:
argocd holds the monitors of Kyverno (3 targets), CloudNativePG (1) and the front door's
probes (2), and none of Argo CD's own."""

from typing import Any

import pytest

from app import places
from tests import test_status
from tests.test_overview import page, squares, tiles, verdict
from tests.test_pages import groups, rows
from tests.test_problems import by_kind
from tests.test_status import Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
KYVERNO = "kyverno-svc-metrics"
CNPG = "cloudnative-pg"


def down(cluster: Cluster, job: str) -> None:
    next(t for t in cluster.targets if t["labels"]["job"] == job)["health"] = "down"


def test_a_target_down_marks_the_namespace_it_runs_in_not_its_monitor_s(cluster: Cluster) -> None:
    down(cluster, KYVERNO)
    shown = tiles(page())
    assert shown["kyverno"][::2] == (
        "down",
        "kyverno Platform · Down · 2/3 up · pods 3/3 · alerts 0",
    )
    assert shown["argocd"][::2] == ("ok", "argocd Platform · Healthy · pods 5/5 · alerts 0")
    assert "Down kyverno namespace 1 of 3 targets not up" in verdict(page())[1]
    (problem,) = by_kind("target down")
    assert (problem["namespace"], problem["name"]) == ("kyverno", "kyverno")


def test_a_problem_s_id_does_not_change_with_its_namespace(cluster: Cluster) -> None:
    """The on-call check knows a problem by its id: a hash of its monitor and endpoint."""
    down(cluster, CNPG)
    (problem,) = by_kind("target down")
    assert (problem["namespace"], problem["id"]) == ("cnpg-system", "7e573b6905698c6c")


def test_the_front_door_s_probes_are_the_front_door_s(cluster: Cluster) -> None:
    down(cluster, "front-door")
    shown = tiles(page())
    assert shown["envoy-gateway-system"][::2] == (
        "down",
        "envoy-gateway-system Platform · Down · 1/2 up · pods 2/2 · alerts 0",
    )
    (problem,) = by_kind("target down")
    assert problem["namespace"] == places.FRONT_DOOR == "envoy-gateway-system"


def test_a_monitor_without_targets_is_in_the_one_namespace_it_selects(cluster: Cluster) -> None:
    """Kyverno's pods gone: its Service has no endpoint, so there is no target to be down."""
    cluster.targets = [t for t in cluster.targets if t["labels"]["namespace"] != "kyverno"]
    shown = tiles(page())
    assert (shown["kyverno"][0], shown["argocd"][0]) == ("down", "ok")
    assert "1 monitor without targets" in shown["kyverno"][2]


def test_an_alert_is_counted_in_its_own_namespace_only(cluster: Cluster) -> None:
    alert = next(a for a in cluster.alerts if a["labels"]["alertname"] == "KubeJobFailed")
    alert["labels"]["namespace"] = "kyverno"
    shown = tiles(page())
    assert shown["kyverno"][2].endswith("alerts 1")  # not its monitor's job: not marked
    assert (shown["kyverno"][0], shown["argocd"][2][-8:]) == ("ok", "alerts 0")


@pytest.mark.parametrize("namespace", ["kyverno", "cnpg-system", "envoy-gateway-system"])
def test_a_square_s_link_shows_its_monitor_s_row(namespace: str) -> None:
    shown = squares(page(), namespace)
    assert shown
    for _, href, _, _ in shown:
        url, _, row = href.partition("#")
        assert url == f"/monitors?q={namespace}"
        assert row in rows(page(url))
    assert "argocd" in groups(page("/monitors"))  # that tab still groups by monitor


def test_a_target_without_a_namespace_stays_with_its_monitor() -> None:
    monitor = {"namespaces": None, "targets": [{"job": "x", "namespace": None}]}
    assert places.of("argocd", monitor) == ["argocd"]


def test_an_alert_without_a_namespace_is_where_its_job_s_target_is(cluster: Cluster) -> None:
    """`absent(up{job=...} == 1)` answers the job alone (ArgoCDDown)."""
    cluster.alerts.append(
        {
            "labels": {"alertname": "KyvernoDown", "job": KYVERNO, "severity": "ticket"},
            "annotations": {},
            "state": "firing",
            "activeAt": "2026-12-12T20:00:00Z",
        }
    )
    shown = tiles(page())
    assert (shown["kyverno"][0], shown["kyverno"][2][-8:]) == ("warn", "alerts 1")
    assert "Alert kyverno namespace firing KyvernoDown" in verdict(page())[1]
    assert (shown["argocd"][0], shown["argocd"][2][-8:]) == ("ok", "alerts 0")


def test_a_front_door_probe_without_a_target_is_the_front_door_s_too() -> None:
    """Live, a probe always has its hostname as a target; at a past moment (PT-365) it can
    have none."""
    probe: dict[str, Any] = {
        "kind": "Probe",
        "name": "front-door-x",
        "namespaces": None,
        "targets": [],
    }
    assert places.of("argocd", probe) == [places.FRONT_DOOR]
