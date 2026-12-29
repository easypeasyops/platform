"""Namespaces with workloads or CronJobs and no monitor of their own (PT-360), over the same
recordings as the Overview: twelve hold pods and no monitor, deploybot-ops among them, an app's
(labelled here: the namespaces' recording leaves it out)."""

import re

import pytest

from app import cronjobs, monitors, status
from tests import test_cronjobs, test_pages, test_replicas, test_status
from tests.test_overview import page, tiles
from tests.test_problems import by_kind, problems
from tests.test_status import Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
DRILL = ("restore-drill", "drill-aipostit-prod")


@pytest.fixture(autouse=True)
def deploybot(cluster: Cluster) -> None:
    labels = {monitors.APP_LABEL: "deploybot", status.ENV_LABEL: "ops"}
    cluster.bodies["namespaces"]["items"].append(
        {"metadata": {"name": "deploybot-ops", "labels": labels}}
    )


def failed_drill(cluster: Cluster) -> None:
    """A CronJob whose latest Job failed, in a namespace with nothing else."""
    cluster.bodies["cronjobs"] = {key: {"data": {"result": []}} for key in cronjobs.QUERIES}
    namespace, name = DRILL
    test_cronjobs.series(cluster, "info").append(
        {
            "metric": {"namespace": namespace, "cronjob": name, "schedule": "0 16 * * *"},
            "value": [test_cronjobs.NOW, "1"],
        }
    )
    test_cronjobs.answer(cluster, "next", DRILL, test_cronjobs.NOW + 3600)
    test_cronjobs.job(cluster, DRILL, "drill-1", test_cronjobs.NOW - 60, failed=True)


def test_every_namespace_with_workloads_has_a_row_and_an_app_s_says_no_monitor() -> None:
    shown = tiles(page())
    assert shown["deploybot-ops"][::2] == (
        "ok",
        "deploybot-ops App · Healthy · no monitor · pods 1/1 · alerts 0",
    )
    # The platform's that nothing scrapes: not said.
    assert shown["backups"][::2] == ("ok", "backups Platform · Healthy · pods 1/1 · alerts 0")
    assert "cnpg-system" in shown and "local-path-storage" in shown
    assert list(shown)[:3] == ["aipostit-prod", "aipostit-staging", "deploybot-ops"]


def test_no_monitor_is_a_note_never_a_problem(cluster: Cluster) -> None:
    cluster.alerts.clear()
    assert problems() == []


def test_no_pod_ready_without_a_monitor_is_down_and_a_problem(cluster: Cluster) -> None:
    test_replicas.answer(cluster, "ready", "deploybot-ops", 0)
    test_replicas.answer(cluster, "none", "deploybot-ops", 1)
    tone, _, said = tiles(page())["deploybot-ops"]
    assert (tone, "Down" in said, "pods 0/1" in said) == ("down", True, True)
    assert "a workload has no pod ready" in page()  # why, in the verdict
    (down,) = by_kind("replicas")
    assert (down["namespace"], down["severity"]) == ("deploybot-ops", "critical")


def test_a_failed_cronjob_without_a_monitor_is_a_problem(cluster: Cluster) -> None:
    failed_drill(cluster)
    assert tiles(page())["restore-drill"][0] == "warn"
    (failed,) = by_kind("CronJob")
    assert (failed["namespace"], failed["name"], failed["severity"]) == (*DRILL, "critical")


def test_an_alert_in_it_is_counted_and_unknown_alerts_are_never_healthy(
    cluster: Cluster, uncached: None
) -> None:
    alert = next(a for a in cluster.alerts if a["labels"]["alertname"] == "KubeJobFailed")
    alert["labels"]["namespace"] = "deploybot-ops"
    assert tiles(page())["deploybot-ops"][2].endswith("pods 1/1 · alerts 1")
    status._last_good.clear()
    cluster.down = {"alerts"}
    assert tiles(page())["deploybot-ops"][0] == "unknown"


def bare(url: str) -> list[str]:
    """The namespaces the Monitors tab names as having no monitor of their own."""
    line = re.findall(r"No monitor of its own.*?</p>", page(url), re.S)
    return re.findall(r'href="/#d-(.*?)"', line[0]) if line else []


def test_the_monitors_tab_names_it_in_one_line_and_its_details_have_its_cronjobs(
    cluster: Cluster,
) -> None:
    failed_drill(cluster)
    assert "latest Job drill-1 failed" in test_cronjobs.details("restore-drill")
    assert bare("/monitors?q=restore-drill") == ["restore-drill"]
    assert test_pages.groups(page("/monitors?q=restore-drill")) == []
    assert bare("/apps/deploybot") == ["deploybot-ops"]
    assert "deploybot-ops" in bare("/monitors")
    assert bare("/monitors?show=problems") == []
    assert "deploybot-ops" not in bare("/monitors?show=platform")


def test_kubernetes_never_answering_still_shows_no_row(cluster: Cluster) -> None:
    cluster.down = {"namespaces"}
    assert tiles(page()) == {}


def test_a_restore_drill_s_scratch_database_is_not_counted() -> None:
    """It has no instance ready while it restores, by design: its CronJob says whether the
    drill worked (PT-360)."""
    for query in status.REPLICAS.values():
        assert query.count("cnpg_cluster_spec_instances{") == query.count(
            'exported_namespace!="restore-drill"'
        )
    assert 'exported_namespace!="restore-drill"' in status.REPLICAS["none"]
