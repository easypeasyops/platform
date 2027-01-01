"""What a namespace's tile opens on the Overview (PT-394), over tests/test_status.py's
recording: the view's part, before any page draws it."""

import asyncio
import json
import re
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app import failed, monitors, pages, profile, status
from tests import test_overview, test_status
from tests.test_status import FIXTURES, Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)


def tiles() -> dict[str, dict[str, Any]]:
    async def read() -> tuple[Any, ...]:
        return (
            await monitors.read(),
            await status.read(),
            await failed.read(),
            await profile.read(),
        )

    model, found, requests, profiles = asyncio.run(read())
    labels = (monitors.last_good("kubernetes") or {}).get("labels")
    view = pages.overview(
        model, found, [], NOW, requests=requests, profiles=profiles, labels=labels
    )
    return {tile["name"]: tile for tile in view["namespaces"]}


def test_a_namespace_s_details_have_the_same_parts_whatever_it_runs() -> None:
    parts = {tuple(tile["detail"]) for tile in tiles().values()}
    assert parts == {
        (
            *(
                "alerts",
                "work",
                "budgets",
                "monitors",
                "links",
                "cron",
                "reasons",
                "failed",
                "facts",
            ),
            *("requests", "behind_staging"),
        )
    }
    assert {tuple(tile["detail"]["work"]) for tile in tiles().values()} == {
        ("pods", "restarts", "memory", "closest", "cpu", "scale", "database")
    }
    groups = {
        tuple((g["title"], *g["rows"]) for g in t["detail"]["facts"]) for t in tiles().values()
    }
    assert groups == {
        (
            ("What it is", "app", "environment", "age", "image"),
            ("Where it comes from", "Argo CD", "state", "source"),
            ("Guardrails", "pods run", "network", "disruption"),
        )
    }


def test_its_alerts_are_the_ones_its_tile_counts_with_their_runbook(cluster: Cluster) -> None:
    tile = tiles()["aipostit-prod"]
    assert tile["cells"]["alerts"] == "1"
    assert tile["detail"]["alerts"] == [
        {
            "name": "KubeJobFailed",
            "severity": "warning",
            "summary": "Job failed to complete.",
            "description": "Job aipostit-prod/aipostit-sync-buffer-29913435 failed to complete."
            " Removing failed job after investigation should clear this alert on cluster .",
            "since": "998 h ago",
            "value": "1",
            "condition": None,  # tests/test_reasons.py has the rules
            "left_out": 0,
            "held": None,
            "id": pages._alert_id(cluster.alerts[0]["labels"]),
            "dashboard": None,
            "href": "http://prometheus.localhost:8090/alerts?search=KubeJobFailed",
            "runbook": "https://runbooks.prometheus-operator.dev/runbooks/kubernetes/kubejobfailed",
        }
    ]
    assert tiles()["argocd"]["detail"]["alerts"] == []


def test_every_budget_of_the_namespace_is_listed_and_the_ones_near_spent_are_marked(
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


def test_a_namespace_without_an_slo_has_no_budget_and_none_near() -> None:
    tile = tiles()["argocd"]
    assert tile["detail"]["budgets"] == []


def test_what_prometheus_never_said_is_unknown_not_empty(cluster: Cluster) -> None:
    cluster.down |= {"alerts", "slo_budget", "containers", "cronjobs", "replicas", "profile"}
    detail = tiles()["aipostit-prod"]["detail"]
    assert (detail["alerts"], detail["budgets"], detail["cron"]) == (None, None, None)
    assert detail["work"] == {
        "pods": "unknown",
        "restarts": "unknown",
        "memory": "unknown",
        "closest": None,
        "cpu": "unknown",
        "scale": None,
        "database": None,
    }
    assert detail["requests"] is None
    said = {name: value for group in detail["facts"] for name, value in group["rows"].items()}
    # The namespace's labels come from the Kubernetes API, which did answer.
    assert said == {
        "app": "aipostit",
        "environment": "prod",
        "age": "unknown",
        "image": "unknown",
        "Argo CD": "unknown",
        "state": "unknown",
        "source": "unknown",
        "pods run": "restricted",
        "network": "unknown",
        "disruption": "unknown",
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
        "cpu": None,
        "scale": None,
        "database": None,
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


def test_a_platform_namespace_s_profile_says_it_has_no_app_and_no_environment() -> None:
    """PT-405: its own rows, never a blank or a name made up from the namespace's."""
    what = tiles()["argocd"]["detail"]["facts"][0]["rows"]
    assert (what["app"], what["environment"]) == ("none: a platform namespace", "none")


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


def vector(*series: tuple[dict[str, str], float | str]) -> dict[str, Any]:
    result = [{"metric": metric, "value": [0, str(value)]} for metric, value in series]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


PROD = {"namespace": "aipostit-prod"}
APPLICATION = {
    "dest_namespace": "aipostit-prod",
    "name": "aipostit-prod",
    "project": "aipostit",
    "repo": "https://github.com/easypeasyops/aipostit.git",
    "sync_status": "Synced",
    "health_status": "Healthy",
}


IMAGE = "ghcr.io/easypeasyops/aipostit/aipostit"


def profiled(cluster: Cluster, **numbers: float | str) -> None:
    """Gives aipostit-prod a profile: PROFILE's numbers, `numbers` over them."""
    known = {
        "rate": 4.2,
        "half": 0.038,
        "most": 1.25,
        "cpu": 0.03,
        "cpu_requested": 0.25,
        "scale_min": 2,
        "scale_max": 4,
        "disruptions": 1,
        "connections": 3,
        "lag": 0,
        "created": NOW.timestamp() - 17.5 * 86400,
        "policies": 4,
    } | numbers
    cluster.bodies["profile"] = {
        profile.NUMBERS[key]: vector((PROD, value)) for key, value in known.items()
    } | {
        profile.APPLICATIONS: vector((APPLICATION, 1)),
        profile.IMAGES: vector(
            (
                PROD
                | {"image_id": "ghcr.io/easypeasyops/aipostit/aipostit@sha256:1d973866f3bf0123"},
                2,
            )
        ),
        profile.LINE: {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": PROD,
                        # Two steps, three hours with no scrape, then one more, an hour ago.
                        "values": [
                            [NOW.timestamp() - 86400, "2.1"],
                            [NOW.timestamp() - 84600, "4.2"],
                            [NOW.timestamp() - 3600, "0"],
                        ],
                    }
                ],
            },
        },
    }


def test_the_profile_says_what_the_namespace_is_where_from_and_its_guardrails(
    cluster: Cluster,
) -> None:
    profiled(cluster)
    facts = tiles()["aipostit-prod"]["detail"]["facts"]
    assert [group["rows"] for group in facts] == [
        {
            "app": "aipostit",
            "environment": "prod",
            "age": "17 days",
            "image": "sha256:1d973866f3bf",
        },
        {
            "Argo CD": "aipostit",
            "state": "Synced and Healthy",
            "source": "github.com/easypeasyops/aipostit",
        },
        {"pods run": "restricted", "network": "4 policies", "disruption": "1 pod may go down"},
    ]


def test_what_prometheus_has_no_series_for_is_none_only_where_its_source_answers(
    cluster: Cluster,
) -> None:
    """kube-state-metrics knows the namespace (its creation) and Argo CD an Application
    elsewhere: what they don't say of this namespace, it doesn't have."""
    other = APPLICATION | {"dest_namespace": "argocd", "name": "argocd"}
    cluster.bodies["profile"] = {
        profile.NUMBERS["created"]: vector((PROD, NOW.timestamp() - 86400)),
        profile.APPLICATIONS: vector((other, 1)),
    }
    detail = tiles()["aipostit-prod"]["detail"]
    said = {name: value for group in detail["facts"] for name, value in group["rows"].items()}
    assert said == {
        "app": "aipostit",
        "environment": "prod",
        "age": "1 day",
        "image": "none of its own",
        "Argo CD": "none",
        "state": "none",
        "source": "none",
        "pods run": "restricted",
        "network": "none",
        "disruption": "no budget",
    }
    assert detail["requests"] is False


def test_a_source_prometheus_has_nothing_from_is_unknown_never_none() -> None:
    """The recording's Prometheus answers with no series: neither kube-state-metrics nor
    Argo CD is scraped, which says nothing about this namespace."""
    facts = tiles()["aipostit-prod"]["detail"]["facts"]
    assert facts[0]["rows"]["image"] == "unknown"
    assert set(facts[1]["rows"].values()) == {"unknown"}
    assert (facts[2]["rows"]["network"], facts[2]["rows"]["disruption"]) == ("unknown", "unknown")


def test_pods_not_scraped_for_five_minutes_keep_the_line_and_the_speed(cluster: Cluster) -> None:
    profiled(cluster)
    del cluster.bodies["profile"][profile.NUMBERS["rate"]]
    requests = tiles()["aipostit-prod"]["detail"]["requests"]
    assert (requests["rate"], requests["half"]) == (None, "38 ms")
    assert len(requests["lines"]) == 2


def test_an_app_that_does_not_time_its_requests_is_not_said_to_have_none(
    cluster: Cluster,
) -> None:
    profiled(cluster, half="NaN", most="NaN")
    requests = tiles()["aipostit-prod"]["detail"]["requests"]
    assert (requests["rate"], requests["half"], requests["quiet"]) == ("4.2", False, False)


def test_cpu_with_nothing_requested_has_no_bar(cluster: Cluster) -> None:
    profiled(cluster, cpu_requested="NaN")
    cpu = tiles()["aipostit-prod"]["detail"]["work"]["cpu"]
    assert cpu == {"used": "0.03 cores", "width": None, "note": "nothing requested"}


def test_an_application_that_is_not_synced_and_healthy_is_named(cluster: Cluster) -> None:
    profiled(cluster)
    second = APPLICATION | {"name": "aipostit-db", "sync_status": "OutOfSync"}
    cluster.bodies["profile"][profile.APPLICATIONS] = vector((APPLICATION, 1), (second, 1))
    rows = tiles()["aipostit-prod"]["detail"]["facts"][1]["rows"]
    assert rows["Argo CD"] == "aipostit (2 Applications)"
    assert rows["state"] == "aipostit-db OutOfSync Healthy"


def test_the_requests_have_a_rate_a_speed_and_a_line_broken_where_nothing_was_scraped(
    cluster: Cluster,
) -> None:
    profiled(cluster)
    requests = tiles()["aipostit-prod"]["detail"]["requests"]
    assert (requests["rate"], requests["half"], requests["most"]) == ("4.2", "38 ms", "1.2 s")
    # Left edge 24 hours ago, the top the day's most; the step an hour ago is a run alone.
    assert requests["lines"] == ["0,17.0 5,2.0", "230,32.0 230,32.0"]  # a lone step is a dot


def test_no_request_in_the_hour_has_a_rate_and_no_speed_never_0_ms(cluster: Cluster) -> None:
    profiled(cluster, rate=0, half="NaN", most="NaN")
    requests = tiles()["aipostit-prod"]["detail"]["requests"]
    assert (requests["rate"], requests["half"], requests["most"]) == ("0", False, False)
    assert requests["quiet"]


def test_the_workload_says_its_cpu_beside_what_it_requests_its_scale_and_its_database(
    cluster: Cluster,
) -> None:
    profiled(cluster)
    work = tiles()["aipostit-prod"]["detail"]["work"]
    assert work["cpu"] == {"used": "0.03 cores", "width": 12, "note": "of 0.25 requested"}
    assert work["scale"] == "2 to 4 pods"
    assert work["database"] == "3 connections, lag 0 s"


@pytest.mark.parametrize(
    ("staging", "behind"),
    [
        (["1d973866f3bf0123"], False),  # prod's own
        (["2e0a1b2c3d4e5f60"], True),
        (["1d973866f3bf0123", "2e0a1b2c3d4e5f60"], True),  # staging is rolling to the next
        ([], False),  # no pod runs there: unknown, never said to differ
    ],
)
def test_prod_s_details_say_when_it_is_behind_staging(
    cluster: Cluster, staging: list[str], behind: bool
) -> None:
    profiled(cluster)
    prod = (PROD | {"image_id": f"{IMAGE}@sha256:1d973866f3bf0123"}, 2)
    there = {"namespace": "aipostit-staging"}
    cluster.bodies["profile"][profile.IMAGES] = vector(
        prod, *((there | {"image_id": f"{IMAGE}@sha256:{digest}"}, 1) for digest in staging)
    )
    said = {name for name, tile in tiles().items() if tile["detail"]["behind_staging"]}
    assert said == ({"aipostit-prod"} if behind else set())
    assert test_overview.page().count(">behind staging</span>") == behind


def test_prod_is_not_said_to_be_behind_when_the_images_are_unknown(cluster: Cluster) -> None:
    cluster.down.add("profile")
    assert not any(tile["detail"]["behind_staging"] for tile in tiles().values())


def test_the_profile_s_rows_lead_to_argo_cd_and_to_what_was_published(cluster: Cluster) -> None:
    """PT-406: the project, its one Application, the chart's and the image's packages."""
    profiled(cluster)
    what, where, guardrails = tiles()["aipostit-prod"]["detail"]["facts"]
    argocd, packages = (
        "http://argocd.localhost:8090",
        "https://github.com/orgs/easypeasyops/packages",
    )
    assert {row: where["links"][row] for row in where["rows"]} == {
        "Argo CD": f"{argocd}/settings/projects/aipostit",
        "state": f"{argocd}/applications/argocd/aipostit-prod",
        "source": "https://github.com/easypeasyops/aipostit",
    }
    assert what["links"]["image"] == f"{packages}/container/package/aipostit%2Faipostit"
    assert not {"app", "environment", "age"} & set(what["links"]) and guardrails["links"] == {}
    # A namespace no Application deploys into, with no image of its own: nothing to open.
    nowhere = tiles()["argocd"]["detail"]["facts"][1]
    assert nowhere["rows"]["Argo CD"] == "none" and nowhere["links"] == {"image": None}
    assert not re.search(r"<a [^>]*>(unknown|none)[^<]*</a>", test_overview.page())


def test_rows_that_name_several_things_or_none_lead_nowhere(cluster: Cluster) -> None:
    """Two projects, an Application with no name, two repositories, a bare digest."""
    profiled(cluster)
    answers = cluster.bodies["profile"]
    elsewhere = APPLICATION | {"name": "aipostit-prod-jobs", "project": "jobs"}
    answers[profile.APPLICATIONS] = vector((APPLICATION, 1), (elsewhere, 1))
    answers[profile.IMAGES] = vector(
        (PROD | {"image_id": f"{IMAGE}@sha256:1d973866f3bf0123"}, 2),
        (PROD | {"image_id": "ghcr.io/easypeasyops/other/other@sha256:2e0a1b2c3d4e5f60"}, 1),
    )
    what, where, _ = tiles()["aipostit-prod"]["detail"]["facts"]
    assert (where["links"]["Argo CD"], where["links"]["state"]) == (None, None)
    assert what["links"]["image"] is None
    answers[profile.APPLICATIONS] = vector((APPLICATION | {"name": "", "project": ""}, 1))
    answers[profile.IMAGES] = vector(
        (PROD | {"image_id": f"{IMAGE}@sha256:1d973866f3bf0123"}, 2),
        (PROD | {"image_id": "sha256:2e0a1b2c3d4e5f60"}, 1),
    )
    profile._cache = None
    what, where, _ = tiles()["aipostit-prod"]["detail"]["facts"]
    assert (where["links"]["Argo CD"], where["links"]["state"]) == (None, None)
    assert what["links"]["image"] is None


@pytest.mark.parametrize(
    ("where", "page"),
    [
        ("github.com/easypeasyops/platform", "https://github.com/easypeasyops/platform"),
        (
            "ghcr.io/easypeasyops/charts/service",
            "https://github.com/orgs/easypeasyops/packages/container/package/charts%2Fservice",
        ),
        ("quay.io/jetstack/charts/cert-manager", None),  # another registry's page isn't guessed
        ("ghcr.io/easypeasyops", None),
    ],
)
def test_only_github_s_repositories_and_packages_have_a_page(where: str, page: str | None) -> None:
    assert pages._published(where) == page


def test_several_applications_lead_to_their_project_s_list_and_the_page_links_each_row(
    cluster: Cluster,
) -> None:
    profiled(cluster)
    second = APPLICATION | {"name": "aipostit-prod-jobs"}
    cluster.bodies["profile"][profile.APPLICATIONS] = vector((APPLICATION, 1), (second, 1))
    where = tiles()["aipostit-prod"]["detail"]["facts"][1]
    assert where["rows"]["Argo CD"] == "aipostit (2 Applications)"
    assert where["links"]["state"] == "http://argocd.localhost:8090/applications?proj=aipostit"
    text = test_overview.page()
    assert (
        '<a href="http://argocd.localhost:8090/applications?proj=aipostit">Synced and Healthy</a>'
        in text
    )
    assert '<a href="http://argocd.localhost:8090/settings/projects/aipostit">' in text


def test_by_project_the_tiles_are_under_their_argo_cd_project(cluster: Cluster) -> None:
    """PT-407: by name, the namespaces of no project last; a namespace two projects deploy
    into is in the one with more Applications."""
    profiled(cluster)

    def application(namespace: str, name: str, project: str) -> tuple[dict[str, str], int]:
        return APPLICATION | {"dest_namespace": namespace, "name": name, "project": project}, 1

    cluster.bodies["profile"][profile.APPLICATIONS] = vector(
        application("aipostit-prod", "jobs", "a-second"),
        application("aipostit-prod", "aipostit-prod", "aipostit"),
        application("aipostit-prod", "aipostit-prod-db", "aipostit"),
    )
    text = test_overview.page("/?group=project")
    found = test_overview.boxes(text)
    assert list(found) == ["aipostit", "No Argo CD project"]
    assert found["aipostit"][1] == ["aipostit-prod"]
    assert {"aipostit-staging", "kube-system"} < set(found["No Argo CD project"][1])
    assert '<a href="http://argocd.localhost:8090/settings/projects/aipostit" aria-label' in text
    assert "Argo CD projects unknown" not in text


def test_a_missing_project_label_is_unknown_and_comes_last() -> None:
    def into(project: str) -> dict[str, list[dict[str, str]]]:
        return {"applications": [{"project": project}]}

    found = {"a": into("zeta"), "b": into("alpha"), "c": into("")}
    ok = {"word": "Healthy", "tone": "ok"}
    groups = pages._projects([{"name": n, "mark": ok} for n in found], {"namespaces": found})
    assert groups is not None
    assert [(g["title"], g["link"] is not None) for g in groups] == [
        ("alpha", True),
        ("zeta", True),
        ("Project unknown", False),
    ]


def test_with_argo_cd_s_metrics_unknown_the_tiles_are_in_one_list(cluster: Cluster) -> None:
    """No namespace is said to have no project when the projects aren't known."""
    for answered in (True, False):  # Prometheus has no Argo CD series; it didn't answer
        profile._cache = None
        profiled(cluster)
        cluster.bodies["profile"][profile.APPLICATIONS] = vector()
        cluster.down = set() if answered else {"profile"}
        text = test_overview.page("/?group=project")
        assert test_overview.boxes(text) == {} and len(test_overview.listed(text)) == 16
        assert "No Argo CD project" not in text and "Argo CD projects unknown" in text
        assert "Argo CD projects unknown" not in test_overview.page()
