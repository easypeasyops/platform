"""The Overview tab, over the same recording as the alerts' and budgets' read model
(tests/test_status.py), changed the same way: one thing per test."""

import html
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app import pages
from app.main import app
from tests import test_details, test_status
from tests.conftest import Prometheus
from tests.test_status import Cluster

cluster = test_status.cluster  # the recording, behind both APIs, for every test here
healthy = test_status.healthy
client = TestClient(app)


def page(url: str = "/") -> str:
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    return html.unescape(response.text)


def text_of(markup: str) -> str:
    """What a link says, as a screen reader gets it: no tags, and nothing aria-hidden."""
    said = re.sub(r'<span aria-hidden="true">.*?</span>', "", markup)
    return " ".join(re.sub(r"<.*?>", " ", said).split())


def rows(text: str) -> dict[str, str]:
    """Each namespace's tile and the details it opens, by its name."""
    found = {}
    for tile in re.findall(r'<li><a class="tile \w+".*?</a></li>', text, re.S):
        name = re.findall(r'href="#d-(.*?)"', tile)[0]
        detail = rf'<section class="detail \w+" id="d-{re.escape(name)}".*?</section>'
        found[name] = tile + re.findall(detail, text, re.S)[0]
    return found


# The recording's namespaces with a monitor, in the tiles' order; the ones without are
# tests/test_unmonitored.py's.
MONITORED = ["aipostit-prod", "aipostit-staging", "argocd", "monitoring"]


def tiles(text: str) -> dict[str, tuple[str, str, str]]:
    """Each namespace: its details' class, where its details' monitors link goes, and what
    its details say, one fact after another and one left out when it has nothing
    to say: "argocd Platform · Healthy · 4/4 up · pods 5/5 · alerts 0". What the tile itself
    shows is `mark`."""
    found = {}
    for name, row in rows(text).items():
        tile, detail = row.split("</a></li>")

        def head(part: str, detail: str = detail) -> str | None:
            """A part's heading's note, or "unknown" when the part says so."""
            note, body = re.findall(
                rf"<h4>{part}(?: <span class=\"sub\">(.*?)</span>)?</h4>\n(.*)", detail
            )[0]
            return "unknown" if re.match(r'<p class="none">(targets )?unknown', body) else note

        def said(part: str, detail: str = detail) -> str | None:
            found = re.findall(
                rf"<dt>{part}</dt><dd>(.*?)(?: <span class=\"bar\".*?)?</dd>", detail
            )
            return f"{part} {found[0]}" if found else None

        owner = "Platform" if "none: a platform namespace" in detail else "App"
        empty = re.findall(r'<p class="error">(.*?)</p>', detail)
        up = head("Monitors") or ""
        targets = (
            up.removesuffix("a square each target").removesuffix(", ")
            or ('<p class="none">no monitor' in detail and "no monitor")
            or ('<p class="none">targets unknown' in detail and "unknown")
        )
        pods = said("pods")
        cron = head("CronJobs")
        budgets = [int(left) for left in re.findall(r"<b>(-?\d+)%</b>", detail)]
        slo = (
            "SLO unknown"
            if "<h4>Error budget left" in detail
            and re.search(r"Error budget left.*?</h4>\n<p class=\"none\">unknown", detail)
            else f"SLO {min(budgets)}%"
            if budgets
            else None
        )
        facts = [
            f"{name} {owner}",
            text_of(re.findall(r'<span class="pill \w+">(.*?)</span>', detail)[0]),
            targets and " ".join([targets, *empty]),
            pods and pods.removesuffix(" ready"),
            said("restarts"),
            said("memory"),
            cron and f"cron {cron}",
            "alerts " + re.findall(r'<h4>Alerts firing <span class="sub">(.*?)</span>', detail)[0],
            slo,
        ]
        tone = re.findall(r'<section class="detail (\w+)"', detail)[0]
        href = re.findall(r'<a href="([^"]*)">All its monitors</a>', detail)[0]
        found[name] = (tone, href, " · ".join(f for f in facts if f))
    return found


def mark(text: str, namespace: str) -> tuple[str, str]:
    """All a namespace's tile shows beside its name: its colour's class, and the word for it,
    which is only hovered or read aloud."""
    tile = rows(text)[namespace].split("</a></li>")[0]
    tone, word = re.findall(r'<a class="tile (\w+)" href="#d-.*?" title="(.*?)">', tile)[0]
    assert text_of(tile) == f"{namespace} , {word}"  # and nothing else
    assert f'<span class="sr">, {word}</span>' in tile
    return tone, word


def squares(text: str, namespace: str) -> list[tuple[str, str, str, str]]:
    """A namespace's squares: class, link, what it says, and the mark that is drawn."""
    return [
        (tone, href, text_of(body), "".join(re.findall(r'aria-hidden="true">(.)<', body)))
        for tone, href, body in re.findall(
            r'<a class="square (\w+)" href="(.*?)" title=".*?">(.*?)</a>', rows(text)[namespace]
        )
    ]


def test_one_tile_per_namespace_marked_by_its_worst_monitor() -> None:
    text = page()
    shown = tiles(text)
    assert {name: shown[name] for name in MONITORED} == {
        # An alert that is only in the namespace is counted, but it is the budget, spent,
        # that marks these two.
        "aipostit-prod": (
            "warn",
            "/monitors?q=aipostit-prod",
            "aipostit-prod App · Alert · 2/2 up · pods 4/4 · alerts 1 · SLO -1501%",
        ),
        "aipostit-staging": (
            "warn",
            "/monitors?q=aipostit-staging",
            "aipostit-staging App · Alert · 1/1 up · pods 3/3 · alerts 0 · SLO -769%",
        ),
        "argocd": (
            "ok",
            "/monitors?q=argocd",
            "argocd Platform · Healthy · pods 5/5 · alerts 0",
        ),
        # PrometheusDuplicateTimestamps, on kps-prometheus's job: on the other monitors'
        # rows too, and one alert.
        "monitoring": (
            "warn",
            "/monitors?q=monitoring",
            "monitoring Platform · Alert · 5/5 up · pods 7/7 · alerts 1",
        ),
    }
    assert [name for name in shown if name in MONITORED] == MONITORED
    # The same shell as the Monitors tab: its summary line, and no notice.
    assert "<b>14 / 14</b> targets up" in text
    assert '<b class="warn">2</b> alerts firing</span>' in text
    assert "has not answered" not in text
    assert "Showing" not in text  # the Monitors tab's count of filtered rows


def test_the_side_bar_has_every_tab_and_marks_the_one_shown() -> None:
    current = '<a href="{}" aria-current="page">{}'
    assert current.format("/", "Overview") in page("/")
    assert '<a href="/monitors">Monitors<span class="badge"' in page("/")
    for url in ("/monitors", "/apps/aipostit"):
        assert current.format("/monitors", "Monitors") in page(url)
        assert '<a href="/">Overview</a>' in page(url)


def test_the_side_bar_sets_what_is_not_the_cluster_s_state_apart() -> None:
    groups = re.findall(r'<nav class="tabs.*?" aria-label="(.*?)">(.*?)</nav>', page(), re.S)
    assert [(name, re.findall(r'<a href="(.*?)"', links)) for name, links in groups] == [
        ("The cluster now", ["/", "/monitors", "/graph"]),
        ("About the platform", ["/skills", "/radar", "/learn"]),
    ]


def test_the_overview_is_the_verdict_then_the_namespaces_and_the_last_day_at_the_end() -> None:
    found = re.findall(r'<h2 id="(\w+)"', page())
    assert found == ["verdict", "namespaces", "environments", "history"]


def counted(text: str) -> str:
    """What the namespaces' heading says."""
    return text_of(re.findall(r'<h2 id="namespaces" class="title">(.*?)</h2>', text)[0])


def test_the_heading_counts_the_tiles_when_all_are_healthy(healthy: Cluster) -> None:
    text = page()
    assert counted(text) == "Namespaces 16, all Healthy"
    assert len(rows(text)) == 16
    assert "<table" not in text.split('id="namespaces"')[1].split('id="d-')[0]  # tiles, no table


def test_the_namespaces_heading_counts_the_ones_not_healthy(healthy: Cluster) -> None:
    next(t for t in healthy.targets if t["labels"]["job"] == "aipostit")["health"] = "down"
    text = page()
    assert counted(text) == "Namespaces 1 of 16 not healthy"


def test_an_unknown_namespace_is_counted_as_not_healthy(healthy: Cluster) -> None:
    healthy.down = {"alerts"}
    assert counted(page()) == "Namespaces 16 of 16 not healthy"


def boxes(text: str) -> dict[str, tuple[str, list[str]]]:
    """The boxes, in order: each one's status ("" when its title says it), its namespaces."""
    found = {}
    for box in re.findall(r'<section class="proj.*?</section>', text, re.S):
        heading = re.findall(r'<h3 class="owner"><span>(.*?)</span>(.*?)</h3>', box)
        ((name, rest),) = heading
        tone = re.findall(r'<span class="pill (\w+)"', rest)
        found[name] = (tone[0] if tone else "", re.findall(r'href="#d-([\w-]+)"', box))
    return found


def listed(text: str) -> list[str]:
    """The namespaces' tiles, in order."""
    return re.findall(r'<li><a class="tile \w+" href="#d-([\w-]+)"', text)


ENV = "easypeasyops.github.io/env"


@pytest.mark.parametrize("url", ["/", "/?group=", "/?group=nonsense"])
def test_the_tiles_are_one_list_by_name_until_grouped(url: str) -> None:
    text = page(url)
    names = listed(text)
    assert len(names) == 16 and names == sorted(names)
    assert names[2:4] == ["argo-rollouts", "argocd"]  # the platform's among the apps'
    assert boxes(text) == {}
    assert '<a href="/" aria-current="true">None</a>' in text


@pytest.mark.parametrize("group", ["status", "component", "environment", "project"])
def test_every_namespace_is_in_one_box_whatever_they_are_grouped_by(
    cluster: Cluster, group: str
) -> None:
    test_details.profiled(cluster)
    text = page(f"/?group={group}")
    assert boxes(text)
    grouped = [name for _, names in boxes(text).values() for name in names]
    assert sorted(grouped) == listed(page())
    assert re.findall(r'aria-current="true">(.*?)</a>', text) == [pages.GROUP_BY[group]]


def test_by_component_the_apps_come_first_then_the_platform_s(healthy: Cluster) -> None:
    text = page("/?group=component")
    assert '<span>aipostit</span> <span class="tag app">App</span>' in text
    assert boxes(text) == {
        "aipostit": ("ok", ["aipostit-prod", "aipostit-staging"]),
        "Argo CD": ("ok", ["argocd"]),
        "Front door": ("ok", ["envoy-gateway-system"]),
        "Kyverno": ("ok", ["kyverno"]),
        "Databases and backups": ("ok", ["backups", "cnpg-system"]),
        "Argo Rollouts": ("ok", ["argo-rollouts"]),
        "cert-manager": ("ok", ["cert-manager"]),
        "External Secrets": ("ok", ["external-secrets"]),
        "Monitoring and logs": ("ok", ["event-exporter", "monitoring"]),
        # The recording is from before the ops namespaces had an app's label.
        "Kubernetes and other tools": (
            "ok",
            ["deploybot-ops", "kube-system", "local-path-storage", "servicemonitor-ops"],
        ),
    }


def test_by_status_the_worst_box_is_first() -> None:
    def tile(name: str, word: str, tone: str) -> dict[str, Any]:
        return {"name": name, "mark": {"word": word, "tone": tone}}

    found = pages._statuses(
        [
            tile("a", "Healthy", "ok"),
            tile("b", "Near a limit", "warn"),
            tile("c", "Unknown", "unknown"),
            tile("d", "Down", "down"),
            tile("e", "Alert", "warn"),
            tile("f", "Down, no pod ready", "fatal"),
            tile("g", "Alert", "warn"),
        ]
    )
    assert [(box["title"], [t["name"] for t in box["namespaces"]]) for box in found] == [
        ("Down", ["d", "f"]),
        ("Alert", ["e", "g"]),
        ("Near a limit", ["b"]),
        ("Unknown", ["c"]),
        ("Healthy", ["a"]),
    ]


def test_by_environment_prod_is_first_and_the_platform_last() -> None:
    owners = {"kyverno": "platform", "a-ops": "app", "a-prod": "app", "a-dev": "app", "b": "app"}
    ok = {"word": "Healthy", "tone": "ok"}
    found = pages._environments(
        [{"name": name, "owner": owner, "mark": ok} for name, owner in owners.items()],
        {"a-ops": {ENV: "ops"}, "a-prod": {ENV: "prod"}, "a-dev": {ENV: "dev"}, "kyverno": {}},
    )
    assert [(box["title"], [t["name"] for t in box["namespaces"]]) for box in found] == [
        ("prod", ["a-prod"]),
        ("ops", ["a-ops"]),
        ("dev", ["a-dev"]),
        ("No environment", ["b"]),
        ("platform", ["kyverno"]),
    ]


def test_a_namespace_no_group_names_is_in_the_last_box() -> None:
    tile = {"name": "brand-new", "mark": {"word": "Healthy", "tone": "ok"}}
    (box,) = pages._platform([tile], [])
    assert (box["title"], box["namespaces"]) == ("Kubernetes and other tools", [tile])


@pytest.mark.parametrize(
    ("tile", "line", "box"),
    [
        ("ok", "ok", "ok"),
        ("warn", "ok", "warn"),  # cert-manager on 2026-12-30: its tile yellow, its line Healthy
        ("ok", "down", "down"),
        ("unknown", "ok", "unknown"),
        ("unknown", "warn", "warn"),
        ("fatal", "warn", "down"),
    ],
)
def test_a_box_is_marked_by_the_worst_of_its_tiles_and_lines(
    tile: str, line: str, box: str
) -> None:
    (found,) = pages._platform(
        [{"name": "kyverno", "mark": {"word": tile, "tone": tile}}],
        [{"group": "Kyverno", "word": line, "tone": line}],
    )
    assert found["tone"] == box


def test_a_box_with_an_alert_says_so_over_a_limit_that_is_near() -> None:
    near = {"name": "kyverno", "mark": {"word": "Near a limit", "tone": "warn"}}
    (found,) = pages._platform([near], [{"group": "Kyverno", "word": "Alert", "tone": "warn"}])
    assert found["word"] == "Alert"


def parts(detail: str) -> list[tuple[str, str]]:
    """A namespace's details: each part's heading and what it says."""
    return [
        (text_of(heading), text_of(body))
        for heading, body in re.findall(
            r'<div class="part">\n<h4>(.*?)</h4>(.*?)\n</div>', detail, re.S
        )
    ]


PARTS = ["Alerts firing", "Workload", "Error budget left", "Requests", "CronJobs", "Monitors"]


def test_every_namespace_s_details_have_the_same_six_parts_in_the_same_order() -> None:
    found = rows(page())
    assert len(found) == 16
    for row in found.values():
        headings = [heading for heading, _ in parts(row)]
        assert [h[: len(p)] for h, p in zip(headings, PARTS, strict=True)] == PARTS


def test_a_part_with_nothing_says_so_and_is_still_there() -> None:
    """argocd in the recording: no alert, no container metrics, no SLO, no CronJob."""
    assert parts(rows(page())["argocd"])[:5] == [
        ("Alerts firing 0", "none"),
        ("Workload", "pods 5/5 ready"),
        ("Error budget left last 30 days", "no SLO here"),
        ("Requests without probes and scrapes", "no request metrics here"),
        ("CronJobs", "none"),
    ]


def test_a_part_whose_source_never_answered_says_unknown_not_none(cluster: Cluster) -> None:
    cluster.down = {"alerts", "slo_budget", "cronjobs", "failed", "profile"}
    said = dict(parts(rows(page())["aipostit-prod"]))
    assert said["Alerts firing unknown"].startswith("unknown")
    assert said["Error budget left last 30 days"].startswith("unknown")
    assert said["Requests without probes and scrapes"] == (
        "rate and speed unknown: Prometheus has not answered "
        "5xx unknown: Prometheus has not answered"
    )
    assert said["CronJobs"].startswith("unknown")


def test_a_tile_is_yellow_for_a_budget_at_a_tenth_left_or_less(healthy: Cluster) -> None:
    for series, left in zip(healthy.budgets, ("0.1", "0.11", "0.5", "0.11"), strict=True):
        series["value"][1] = left  # prod's latency, staging's latency, then availability
    text = page()
    assert mark(text, "aipostit-prod") == ("warn", "Near a limit")
    assert "<b>10% (near its limit)</b>" in rows(text)["aipostit-prod"]
    assert mark(text, "aipostit-staging") == ("ok", "Healthy")
    # The tile's colour only: the namespace is still Healthy, and not counted as needing you.
    assert tiles(text)["aipostit-prod"][0] == "ok"
    assert "Nothing needs you" in text
    assert counted(text) == "Namespaces 16, all Healthy"


def test_the_details_list_the_failed_requests_by_route_with_every_window(
    cluster: Cluster,
) -> None:
    code = {"namespace": "aipostit-prod", "route": "/{code}", "status": "500", "slo": "x"}
    cluster.bodies["failed"] = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": code, "value": [0, "3"]}]},
    }
    assert dict(parts(rows(page())["aipostit-prod"]))["Requests without probes and scrapes"] == (
        "5xx in the last 5 min 15 min 1 h 24 h 500 /{code} 3 3 3 3 all requests 3 3 3 3"
    )


def test_the_fonts_are_served_by_the_app_itself() -> None:
    response = TestClient(app).get("/static/fonts/ibm-plex-sans-condensed-400.woff2")
    assert response.status_code == 200
    assert response.content[:4] == b"wOF2"
    assert "https://" not in page("/").split("</style>")[0]  # no font from elsewhere


def test_a_tile_opens_its_details_which_link_to_the_monitors_tab_filtered_to_it() -> None:
    assert '<a class="tile warn" href="#d-monitoring" title="Alert">' in page()
    assert '<section class="detail warn" id="d-monitoring"' in page()
    text = page(tiles(page())["monitoring"][1])
    assert 'name="q" type="search" value="monitoring"' in text
    assert re.findall(r'<h2 class="group">\s*<span class="mono">(.*?)</span>', text) == [
        "monitoring"
    ]


def test_every_target_is_a_square_that_names_its_monitor_endpoint_and_state() -> None:
    text = page()
    assert squares(text, "aipostit-prod") == [
        (
            "up",
            "/monitors?q=aipostit-prod#ServiceMonitor/aipostit-prod/aipostit",
            f"aipostit · http://10.244.0.{pod}:9100/metrics · up",
            "",
        )
        for pod in (32, 8)
    ]
    # argocd's monitors scrape Kyverno, CloudNativePG and the front door (PT-361).
    scraped = ("cnpg-system", "envoy-gateway-system", "kyverno")
    assert [len(squares(text, ns)) for ns in (*MONITORED, *scraped)] == [2, 1, 0, 5, 1, 2, 3]
    tiles_details = "".join(rows(text).values())  # a component's details have them too
    assert tiles_details.count('<a class="square ') == 14  # the summary line's 14 targets
    # Hovering shows what the link says.
    assert all(
        title == said
        for title, said in re.findall(r'title="(.*?)"><span class="sr">(.*?)</span>', text)
    )
    # The square's link is its monitor's row, which the Monitors tab has under that id.
    assert '<section id="ServiceMonitor/aipostit-prod/aipostit" class="detail mdetail' in page(
        "/monitors?q=aipostit-prod"
    )


def test_a_target_down_turns_its_tile_down_and_its_square_down_with_a_cross(
    cluster: Cluster,
) -> None:
    down = next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")
    down["health"] = "down"
    text = page()
    assert tiles(text)["kyverno"] == (
        "down",
        "/monitors?q=kyverno",
        "kyverno Platform · Down · 2/3 up · pods 3/3 · alerts 0",
    )
    assert '<span class="pill down">Down</span>' in text
    marks = [
        (tone, said.rsplit(" · ", 1)[1], mark) for tone, _, said, mark in squares(text, "kyverno")
    ]
    assert sorted(marks) == [("down", "down", "×")] + [("up", "up", "")] * 2
    (cross,) = [said for tone, _, said, _ in squares(text, "kyverno") if tone == "down"]
    assert cross.startswith("kyverno · http://10.244.0.")


def test_down_wins_over_an_alert_and_a_spent_budget(cluster: Cluster) -> None:
    next(t for t in cluster.targets if t["labels"]["job"] == "aipostit")["health"] = "down"
    assert tiles(page())["aipostit-prod"][2] == (
        "aipostit-prod App · Down · 1/2 up · pods 4/4 · alerts 1 · SLO -1501%"
    )


def test_a_monitor_with_no_targets_turns_its_tile_down(cluster: Cluster) -> None:
    cluster.targets = [t for t in cluster.targets if t["labels"]["job"] != "cloudnative-pg"]
    text = page()
    assert tiles(text)["cnpg-system"][::2] == (
        "down",
        "cnpg-system Platform · Down · 0/0 up 1 monitor without targets · pods 2/2 · alerts 0",
    )
    assert len(squares(text, "cnpg-system")) == 0  # a square is a target: it has none


def test_an_alert_that_is_only_in_the_namespace_leaves_the_tile_healthy(cluster: Cluster) -> None:
    """The Monitors tab's rule: KubeJobFailed is on no job that aipostit's monitor scrapes."""
    cluster.budgets[:] = [b for b in cluster.budgets if b["metric"]["namespace"] != "aipostit-prod"]
    assert tiles(page())["aipostit-prod"][::2] == (
        "ok",
        "aipostit-prod App · Healthy · 2/2 up · pods 4/4 · alerts 1",
    )


def test_a_target_prometheus_has_not_scraped_yet_is_unknown_not_up(cluster: Cluster) -> None:
    next(t for t in cluster.targets if t["labels"]["job"] == "aipostit")["health"] = "unknown"
    text = page()
    tone, _, said, mark = squares(text, "aipostit-prod")[0]
    assert (tone, said.rsplit(" · ", 1)[1], mark) == ("unknown", "unknown", "?")
    assert tiles(text)["aipostit-prod"][0] == "down"  # like its row: a target that isn't up


def test_every_row_says_its_state_and_every_square_is_a_link_that_does(cluster: Cluster) -> None:
    targets = cluster.targets
    next(t for t in targets if t["labels"]["job"] == "kyverno-svc-metrics")["health"] = "down"
    next(t for t in targets if t["labels"]["job"] == "aipostit")["health"] = "unknown"
    text = page()
    # A tile is one link that says its namespace and then its state, Healthy too.
    assert mark(text, "aipostit-prod") == ("down", "Down")
    assert mark(text, "argocd") == ("ok", "Healthy")
    shown = tiles(text)
    assert [shown[ns][2].split(" · ")[1] for ns in (*MONITORED, "kyverno")] == [
        "Down",
        "Alert",
        "Healthy",
        "Alert",
        "Down",
    ]
    squares_said = [
        text_of(body)
        for row in rows(text).values()
        for body in re.findall(r'<a class="square \w+" href="/monitors\?q=.*?">(.*?)</a>', row)
    ]
    assert len(squares_said) == 14
    assert sorted({said.split()[-1] for said in squares_said}) == ["down", "unknown", "up"]


def test_prometheus_never_answering_shows_nothing_as_healthy(
    cluster: Cluster, env_prometheus: Prometheus
) -> None:
    cluster.down = {"targets", "alerts", "slo_budget", "replicas"}
    env_prometheus.down = {"images", "applications"}  # the environments' (app/environments.py)
    text = page()
    assert "Stale: see the notice" in text
    assert "Prometheus has not answered yet: the targets are unknown." in text
    assert "Prometheus's alerts API has not answered yet: the alerts are unknown." in text
    assert {tile[::2] for tile in tiles(text).values()} >= {
        (
            "unknown",
            "kyverno Platform · Unknown · unknown · pods unknown · alerts unknown · SLO unknown",
        )
    }
    assert {tone for tone, _, _ in tiles(text).values()} == {"unknown"}
    assert mark(text, "kyverno") == ("unknown", "Unknown")
    assert "Healthy" not in text
    assert '<a class="square' not in text
    assert tiles(text)["kyverno"][2].split(" · ")[2] == "unknown"  # its targets


def test_alerts_never_answering_leaves_a_tile_with_every_target_up_unknown(
    cluster: Cluster,
) -> None:
    cluster.down = {"alerts"}
    text = page()
    assert tiles(text)["kyverno"][::2] == (
        "unknown",
        "kyverno Platform · Unknown · 3/3 up · pods 3/3 · alerts unknown",
    )
    assert tiles(text)["aipostit-prod"][2].startswith("aipostit-prod App · Alert ")  # its budget
    assert len(squares(text, "kyverno")) == 3  # the targets are known


def test_kubernetes_never_answering_shows_no_tile(cluster: Cluster) -> None:
    cluster.down = {"namespaces", "servicemonitors", "podmonitors", "probes"}
    text = page()
    assert "The Kubernetes API has not answered yet: the monitors are unknown." in text
    assert tiles(text) == {}
    assert "Every scrape target" not in text


def test_the_overview_is_counted_under_its_own_route() -> None:
    labels = {"method": "GET", "route": "/", "status": "200"}
    before = REGISTRY.get_sample_value("http_requests_total", labels) or 0.0
    page()
    assert REGISTRY.get_sample_value("http_requests_total", labels) == before + 1
    assert REGISTRY.get_sample_value(
        "http_request_duration_seconds_count", {"method": "GET", "route": "/"}
    )


def verdict(text: str) -> tuple[str, list[str], str]:
    """The top of the Overview: its sentence, each line of what needs you, and the rest. An
    item's line on what changed is left out: tests/test_changes.py has it."""
    part = text[text.index('<section class="verdict') :].split("</section>")[0]
    part = re.sub(r'\s*<p class="changed">.*?</p>\s*', "", part, flags=re.S)
    (headline,) = re.findall(r'<h2 id="verdict">(.*?)</h2>', part)
    needs = [text_of(item) for item in re.findall(r"<li class=\"\w+\">(.*?)</li>", part)]
    return (
        headline,
        needs,
        " ".join(text_of(p) for p in re.findall(r'<p class="rest">(.*?)</p>', part)),
    )


def test_the_verdict_says_what_needs_you_down_first_and_why() -> None:
    headline, needs, rest = verdict(page())
    # The recording's components file names monitors the recording doesn't have: Down.
    assert headline == "3 namespaces and 7 platform components need you."
    assert [line.split()[0] for line in needs] == ["Down"] * 7 + ["Alert"] * 3
    assert needs[-3:] == [
        "Alert aipostit-prod namespace SLO aipostit-latency budget at -1501%",
        "Alert aipostit-staging namespace SLO aipostit-latency budget at -769%",
        "Alert monitoring namespace firing PrometheusDuplicateTimestamps",
    ]
    # The healthy ones aren't named here: their tiles say so (PT-398).
    assert "Healthy" not in rest and "argocd" not in rest
    assert tiles(page())["argocd"][0] == "ok"


def test_a_target_down_puts_its_namespace_in_the_verdict_with_how_many(cluster: Cluster) -> None:
    next(t for t in cluster.targets if t["labels"]["job"] == "kyverno-svc-metrics")["health"] = (
        "down"
    )
    text = page()
    _, needs, _ = verdict(text)
    assert "Down kyverno namespace 1 of 3 targets not up" in needs
    assert tiles(text)["kyverno"][0] == "down"


def test_a_verdict_with_nothing_wrong_names_no_namespace(healthy: Cluster) -> None:
    headline, needs, rest = verdict(page())
    assert headline == "Nothing needs you: every namespace and platform component is healthy."
    assert needs == []
    assert rest == ""  # no "Healthy:" list: the tiles under it say which are


def test_the_verdict_s_sentence_counts_what_needs_you() -> None:
    def item(tone: str) -> dict[str, Any]:
        return {"name": "x", "tone": tone, "href": "/", "dashboard": None}

    ok, warn, unknown = item("ok"), item("warn"), item("unknown")
    assert pages._verdict([ok], [ok])["headline"] == (
        "Nothing needs you: every namespace and platform component is healthy."
    )
    assert pages._verdict([warn, ok], [ok])["headline"] == "1 namespace needs you."
    assert pages._verdict([ok], [warn, warn])["headline"] == "2 platform components need you."
    assert pages._verdict([unknown], [ok])["headline"] == (
        "Nothing is failing that this page can see, but 1 part is unknown."
    )
    assert pages._verdict([warn], [unknown])["tone"] == "warn"


def test_the_pages_use_four_text_sizes_and_none_under_12px() -> None:
    templates = Path(pages.__file__).parent / "templates"
    sizes = {
        float(size)
        for template in templates.glob("*.html")
        for size in re.findall(r"font(?:-size)?:[^;}\"]*?([\d.]+)px", template.read_text())
    }
    assert sizes == {12, 14, 16, 24}


def test_a_tile_shows_only_its_name_and_colour_and_its_details_say_why(
    cluster: Cluster,
) -> None:
    cluster.bodies["containers"] = json.loads(
        (test_status.FIXTURES / "containers.json").read_text()
    )
    text = page()
    assert mark(text, "aipostit-prod") == ("warn", "Alert")
    assert "alerts 1 · SLO -1501%" in tiles(text)["aipostit-prod"][2]
    assert mark(text, "argocd") == ("ok", "Healthy")
    assert "pods 5/5 · restarts 0 in 1 h · memory 49% of limit" in tiles(text)["argocd"][2]


def test_a_tile_is_yellow_for_an_alert_that_is_only_in_its_namespace(healthy: Cluster) -> None:
    labels = {"alertname": "KubePodNotReady", "namespace": "argocd", "severity": "warning"}
    healthy.alerts.append(
        {"labels": labels, "annotations": {}, "state": "firing", "activeAt": "2026-12-01T00:00:00Z"}
    )
    text = page()
    assert tiles(text)["argocd"][0] == "ok"  # no monitor's problem
    assert mark(text, "argocd") == ("warn", "Alert")


def test_a_tile_whose_alerts_are_unknown_is_unknown(cluster: Cluster) -> None:
    cluster.down = {"alerts"}
    assert mark(page(), "argocd") == ("unknown", "Unknown")


def test_a_runbook_that_is_not_a_web_address_is_not_a_link(cluster: Cluster) -> None:
    cluster.alerts[0]["annotations"]["runbook_url"] = "javascript:alert(1)"
    text = page()
    assert "javascript:" not in text
    assert "Runbook</a>" not in rows(text)["aipostit-prod"]


def test_every_namespace_s_details_open_with_the_same_three_groups_of_its_profile() -> None:
    """PT-401. The recording's Prometheus has no profile series: what it would say is
    unknown, and what the Kubernetes API said of the namespace is there."""
    found = rows(page())
    for row in found.values():
        assert re.findall(r'<div class="fact">\n<h4>(.*?)</h4>', row) == [
            "What it is",
            "Where it comes from",
            "Guardrails",
        ]
    profile = re.findall(
        r'<div class="profile">(.*?)<div class="dgrid">', found["aipostit-prod"], re.S
    )
    assert text_of(profile[0]) == (
        "What it is app aipostit environment prod age unknown image unknown "
        "Where it comes from Argo CD unknown state unknown source unknown "
        "Guardrails pods run restricted network unknown disruption unknown"
    )


def test_the_day_s_requests_are_a_drawing_a_screen_reader_gets_as_words(cluster: Cluster) -> None:
    from tests import test_details

    test_details.profiled(cluster)
    part = rows(page())["aipostit-prod"]
    assert 'role="img" aria-label="Requests a minute over 24 hours, the latest 4.2"' in part
    assert dict(parts(part))["Requests without probes and scrapes"] == (
        "4.2 a minute 38 ms half within 1.2 s 99% within"
    )


def summary(text: str) -> str:
    return text_of(re.findall(r'<section class="summary".*?</section>', text, re.S)[0])


def test_the_summary_says_the_cluster_s_first_certificate_and_fullest_node(
    cluster: Cluster,
) -> None:
    """PT-401."""
    from app import profile
    from tests.test_details import vector

    cluster.bodies["profile"] = {
        profile.CLUSTER["certificate"]: vector(({}, 6219703)),
        profile.CLUSTER["memory"]: vector(({}, 0.694)),
    }
    said = summary(page())
    assert "71 days until the first certificate expires" in said
    assert "69% of the fullest node's memory used" in said


def test_a_cluster_fact_prometheus_has_no_series_for_is_unknown_not_zero() -> None:
    said = summary(page())
    assert "? first certificate's expiry unknown" in said
    assert "? node memory unknown" in said


def test_the_other_tabs_summary_has_no_cluster_facts() -> None:
    assert "certificate" not in summary(page("/monitors"))


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (-200000, "expired a certificate, 2 days ago"),
        (3600, "under a day until the first certificate expires"),
        (86400, "1 day until the first certificate expires"),
    ],
)
def test_a_certificate_expired_or_about_to_is_said_so_never_as_minus_days(
    cluster: Cluster, seconds: int, said: str
) -> None:
    from app import profile
    from tests.test_details import vector

    cluster.bodies["profile"] = {profile.CLUSTER["certificate"]: vector(({}, seconds))}
    assert said in summary(page())
