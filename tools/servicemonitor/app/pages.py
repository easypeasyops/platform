"""The Overview and Monitors tabs: the read models (app/monitors.py, and app/status.py for
the alerts and the SLO budgets) shaped for templates/overview.html and
templates/monitors.html, and for the shell around both (templates/base.html). Filtering is
done here, from the URL, so a filtered link shows the same rows to whoever opens it.

A monitor has a problem when it has a target that isn't up, no target at all, or targets
nobody knows (Prometheus never answered): unknown is never shown as healthy. So does one
with an alert firing on a job it scrapes, or an SLO with no error budget left. An alert
that is only in a namespace it scrapes is shown, dimmed, and is not the monitor's problem.
The Overview's tiles are marked by the same rules, over each namespace's rows and its pods
(a workload with none ready is Down, one short for over a minute Alert) and its containers
(a restart or an OOM kill in the hour is Alert: app/containers.py) and its CronJobs (one
late or whose latest Job failed is Alert, one that never ran Unknown), and so are its
platform components' lines, over their monitors' rows and their own alerts.
"""

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import quote, urlencode

from app import containers, failed, monitors, places, status
from app.components import COMPONENTS, GROUPS

# Where a browser reaches the tools: the front door's `tools` listener on the laptop.
GRAFANA = os.environ.get("GRAFANA_LINK_URL", "http://grafana.localhost:8090")
PROMETHEUS = os.environ.get("PROMETHEUS_LINK_URL", "http://prometheus.localhost:8090")
ARGOCD = os.environ.get("ARGOCD_LINK_URL", "http://argocd.localhost:8090")
# Empty: the cluster has no Headlamp (it is the laptop cluster's only), so no link.
HEADLAMP = os.environ.get("HEADLAMP_LINK_URL", "http://headlamp.localhost:8090")

SHOW = {"all": "All", "problems": "Problems only", "apps": "Apps", "platform": "Platform"}
# Each source of the read model: what the page calls it, and what is unknown without it.
SOURCES = {
    "kubernetes": ("The Kubernetes API", "the monitors"),
    "prometheus": ("Prometheus", "the targets"),
    "alerts": ("Prometheus's alerts API", "the alerts"),
    "slo": ("Prometheus's query API", "the error budgets"),
    "replicas": ("Prometheus's query API", "the pods ready"),
    "containers": ("Prometheus's query API", "the restarts and memory"),
    "cronjobs": ("Prometheus's query API", "the CronJobs"),
}
NO_PODS = {"ready": 0, "desired": 0, "short": 0, "none": 0}  # no workload
# `/api/problems`: what it reads, a page tone's severity, and the platform's runbook, whose
# anchor (`#log-alerts`) an alert's runbook_url names.
PROBLEM_SOURCES = ("kubernetes", "prometheus", "alerts", "replicas", "cronjobs")
SEVERITY = {"down": "critical", "warn": "warning"}
RUNBOOK = "/docs/RUNBOOK.md#"
WORST = ("fatal", "down", "warn", "unknown", "ok")  # tones, in the order a box takes them
# The Overview's `group`: what its tiles are grouped by, "" for one list by name (PT-420).
GROUP_BY = {
    "": "None",
    "status": "Status",
    "app": "App",
    "environment": "Environment",
    "project": "Argo CD project",
}
NEAR = 0.1  # of an error budget left, or less: its namespace's tile is yellow
# When this process first saw each problem that has no start time of its own (all but an
# alert's): its `since`. Forgotten once the problem is gone, and on a restart.
_SEEN: dict[str, str] = {}


def _ago(then: str, now: datetime) -> str:
    when = datetime.fromisoformat(then)
    if when.year == 1:  # Prometheus's zero time: not scraped yet
        return "never"
    seconds = max(int((now - when).total_seconds()), 0)
    if seconds < 120:
        return f"{seconds} s ago"
    if seconds < 7200:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} h ago"


def logs_url(namespaces: list[str]) -> str:
    """Grafana's Explore on VictoriaLogs (the platform's RUNBOOK, Logs): the last hour of
    the namespaces' lines."""
    datasource = {"type": "victoriametrics-logs-datasource", "uid": "victorialogs"}
    expr = f'{{kubernetes.pod_namespace=~"{"|".join(namespaces)}"}}'
    pane = {
        "datasource": "victorialogs",
        "queries": [{"refId": "A", "datasource": datasource, "expr": expr}],
        "range": {"from": "now-1h", "to": "now"},
    }
    panes = quote(json.dumps({"a": pane}, separators=(",", ":")))
    return f"{GRAFANA}/explore?schemaVersion=1&orgId=1&panes={panes}"


def _selector(monitor: dict[str, Any], namespace: str) -> str:
    selector = monitor["selector"]
    if selector is None:
        return "—"
    parts = [f"{key}={value}" for key, value in selector.get("matchLabels", {}).items()]
    parts += [
        f"{e['key']} {e['operator']} {','.join(e.get('values', []))}".strip()
        for e in selector.get("matchExpressions", [])
    ]
    text = ", ".join(parts) or "everything"
    if monitor["namespaces"] is None:
        return f"{text} in every namespace"
    if monitor["namespaces"] != [namespace]:
        return f"{text} in {', '.join(monitor['namespaces'])}"
    return text


def _percent(remaining: float) -> str:
    return f"{round(remaining * 100)}%"  # the real number, below zero too: -1501%


def _budget(slo: dict[str, Any] | None) -> dict[str, Any] | None:
    """The SLO cell: the lowest budget (`left`), or why there is none (`reason`). None:
    unknown, the query never answered."""
    if slo is None:
        return None
    lowest = slo["lowest"]
    if lowest is None:
        # Budgets without a number: too few requests in the SLO's window to count one over.
        return {"left": None, "reason": slo["reason"] or status.TOO_FEW}
    return {
        "left": _percent(lowest["remaining"]),
        "name": lowest["slo"],
        "remaining": lowest["remaining"],
        "width": round(min(max(lowest["remaining"], 0), 1) * 100),  # the bar never overflows
        "spent": lowest["remaining"] <= 0,
    }


def _row(
    ns: dict[str, Any], monitor: dict[str, Any], state: dict[str, Any], now: datetime
) -> dict[str, Any]:
    targets = monitor["targets"]
    up = [t for t in targets or [] if t["health"] == "up"]
    if targets is None:
        status, tone = "unknown", "unknown"
    elif not targets:
        status, tone = "no targets", "warn"
    else:
        status = f"{len(up)}/{len(targets)} up"
        tone = "ok" if len(up) == len(targets) else "down"
    # None: unknown, Prometheus never said which alerts fire.
    alerts = state.get("alerts") and [
        {
            "name": alert["name"],
            "summary": alert["summary"],
            "href": PROMETHEUS + alert["prometheus_path"],
            "dim": alert["match"] == "namespace",
            "labels": alert["labels"],
            "id": _alert_id(alert["labels"]),
        }
        for alert in state["alerts"]
    ]
    slo = _budget(state.get("slo"))
    alerting = any(not alert["dim"] for alert in alerts or []) or bool(
        slo and slo["left"] and slo["spent"]
    )
    # Where its targets are, which is where its alerts are: not always where it lives.
    # Prometheus's alerts page searches rule names, not an alert's labels: the ALERTS
    # series has the namespace.
    scrapes = "|".join(state.get("scrapes", [ns["name"]]))
    alerts_query = quote(f'ALERTS{{namespace=~"{scrapes}"}}')
    return {
        "id": f"{monitor['kind']}/{ns['name']}/{monitor['name']}",
        "name": monitor["name"],
        "kind": monitor["kind"],
        "places": places.of(ns["name"], monitor),
        "status": status,
        "tone": tone,
        "dot": "warn" if alerting and tone == "ok" else tone,
        "problem": tone != "ok" or alerting,
        "alerting": alerting,
        "alerts": alerts,
        "slo": slo,
        "last": _ago(max(t["last_scrape"] for t in targets), now) if targets else "—",
        # Its slowest target's last scrape; None: no target, or its targets are unknown.
        "slowest": f"{max(t['duration_seconds'] for t in targets) * 1000:.0f} ms"
        if targets
        else None,
        "targets": [
            {
                "endpoint": t["endpoint"],
                "health": t["health"],
                "last": _ago(t["last_scrape"], now),
                "duration": f"{t['duration_seconds'] * 1000:.0f} ms",
                "error": t["last_error"],
            }
            for t in targets or []
        ],
        "selector": _selector(monitor, ns["name"]),
        "interval": ", ".join(monitor["intervals"]) or "Prometheus's default",
        "job": ", ".join(sorted({t["job"] for t in targets or []})) or "—",
        # A link that can't be worked out is left out (None), not guessed.
        "links": {
            "Dashboard": f"{GRAFANA}/dashboards?query={quote(ns['app'] or monitor['name'])}",
            "Logs": logs_url(monitor["namespaces"]) if monitor["namespaces"] else None,
            "Alerts": f"{PROMETHEUS}/query?g0.tab=table&g0.expr={alerts_query}",
            "Argo CD": f"{ARGOCD}/applications/argocd/{monitor['application']}"
            if monitor["application"]
            else None,
        },
    }


def _namespaces(
    model: dict[str, Any], status: dict[str, Any], now: datetime, placed: bool = False
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Every namespace with a monitor, a workload or a CronJob (PT-360), with its monitors'
    rows; `placed`, with a row for each monitor that scrapes a target there, wherever the
    monitor is (app/places.py). `status` is status.read()'s answer over `model`,
    monitors.read()'s."""
    apps = model["apps"]
    if apps is None:  # the Kubernetes API never answered
        return []
    # A monitor the status doesn't have (it appeared between the two reads): unknown.
    statuses = {
        (ns["name"], monitor["kind"], monitor["name"]): monitor
        for ns in status["namespaces"] or []
        for monitor in ns["monitors"]
    }
    rows: dict[str, list[dict[str, Any]]] = {
        name: [] for name in (*(status["replicas"] or {}), *(status["cronjobs"] or {}))
    }
    for ns in model["namespaces"]:
        rows.setdefault(ns["name"], [])
        for m in ns["monitors"]:
            state = statuses.get((ns["name"], m["kind"], m["name"]), {})
            parts = places.split(ns["name"], m, state) if placed else [(ns["name"], m, state)]
            for place, part, its in parts:
                rows.setdefault(place, []).append(_row(ns, part, its, now))
    # Apps first, then the platform, each in name order.
    return [
        (
            {
                "name": name,
                "owner": "app" if apps.get(name) else "platform",
                "app": apps.get(name),
            },
            rows[name],
        )
        for name in sorted(rows, key=lambda name: (not apps.get(name), name))
    ]


def _shell(
    model: dict[str, Any], status: dict[str, Any], every: list[dict[str, Any]]
) -> dict[str, Any]:
    """What templates/base.html shows on every tab: the sources that don't answer and the
    summary line, over every monitor's row."""
    lowest = status["summary"]["lowest_budget"]
    targets = [t for row in every for t in row["targets"]]
    return {
        "known": model["namespaces"] is not None,
        "stale": [
            {"name": SOURCES[name][0], "what": SOURCES[name][1], **source}
            for name, source in status["sources"].items()
            if source["stale"]
        ],
        "as_of": min((s["as_of"] for s in status["sources"].values() if s["as_of"]), default=None),
        "summary": {
            "monitors": len(every),
            "kinds": " · ".join(
                f"{sum(row['kind'] == kind for row in every)} {kind}s"
                for kind in ("ServiceMonitor", "PodMonitor", "Probe")
            ),
            "targets_known": model["unclaimed"] is not None,
            "up": sum(t["health"] == "up" for t in targets),
            "targets": len(targets),
            "down": [row["id"].split("/", 1)[1] for row in every if row["tone"] == "down"],
            "alerts": status["summary"]["alerts_firing"],  # None: unknown
            # Firing, and on no monitor's row: counted, so named here.
            "unattached": [
                {"name": alert["name"], "href": PROMETHEUS + alert["prometheus_path"]}
                for alert in status["unattached"] or []
            ],
            "budgets_known": status["sources"]["slo"]["as_of"] is not None,
            "lowest": lowest
            and {
                "left": _percent(lowest["remaining"]),
                "where": f"{lowest['namespace']} · {lowest['slo']}",
                "spent": lowest["remaining"] <= 0,
            },
        },
        # The Monitors tab's count in the side bar: the monitors "Problems only" shows.
        "problems": sum(row["problem"] for row in every),
        "prometheus": PROMETHEUS,
        "grafana": GRAFANA,
        "argocd": ARGOCD,
        "headlamp": HEADLAMP,
    }


def view(
    model: dict[str, Any],
    status: dict[str, Any],
    path: str,
    q: str,
    show: str,
    app: str | None,
    now: datetime,
) -> dict[str, Any]:
    """The Monitors tab."""
    q = q.strip().lower()
    show = show if show in SHOW else "all"
    namespaces = _namespaces(model, status, now)
    groups = []
    bare = []  # shown, with no monitor of its own: named in one line under the cards
    for ns, rows in namespaces:
        if (app is not None and ns["app"] != app) or (
            show in ("apps", "platform") and ns["owner"] != show.removesuffix("s")
        ):
            continue
        mine = q in ns["name"] or q in (ns["app"] or "")
        shown = [
            row
            for row in rows
            if (show != "problems" or row["problem"])
            and (mine or q in row["name"] or any(q in place for place in row["places"]))
        ]
        # Its pods, memory and CronJobs are in its details on the Overview (PT-404).
        if shown:
            groups.append(
                {
                    "name": ns["name"],
                    "owner": ns["owner"],
                    "monitors": sorted(shown, key=lambda row: not row["problem"]),
                }
            )
        elif not rows and mine and show != "problems":
            bare.append(ns["name"])
    return {
        **_shell(model, status, [row for _, rows in namespaces for row in rows]),
        "tab": "monitors",
        "groups": groups,
        "bare": bare,
        "shown": sum(len(group["monitors"]) for group in groups),
        "app": app,
        "q": q,
        "show": show,
        "chips": [
            {
                "label": label,
                "on": show == key,
                "href": path
                + "?" * bool(q or key != "all")
                + urlencode({k: v for k, v in (("q", q), ("show", key)) if v and v != "all"}),
            }
            for key, label in SHOW.items()
        ],
    }


def _mark(
    down: bool, alerting: bool, known: bool, pods: dict[str, int] | None = NO_PODS
) -> tuple[str, str]:
    """A tile's or a component's word and tone: Down wins over Alert,
    Alert over Unknown, and Healthy only when everything is known. `pods` (app/status.py's
    replicas; None: unknown) are Down with a workload none ready, Alert with one short for
    over a minute."""
    if down or (pods is not None and pods["none"]):
        return "Down", "down"
    if alerting or (pods is not None and pods["short"]):
        return "Alert", "warn"
    if not known or pods is None:
        return "Unknown", "unknown"
    return "Healthy", "ok"


def _pods(replicas: dict[str, dict[str, int]] | None, namespace: str) -> dict[str, int] | None:
    """A namespace's pods' counts; None: unknown."""
    return None if replicas is None else replicas.get(namespace, NO_PODS)


def _cron(crons: dict[str, list[dict[str, Any]]] | None, namespace: str) -> dict[str, Any]:
    """A namespace's CronJobs (app/cronjobs.py; None: unknown): their rows, what its details
    say (None: it has none), whether one is late or failed, and whether all are known. A
    suspended one is left out of the count."""
    rows = None if crons is None else crons.get(namespace, [])
    counted = [row for row in rows or [] if row["state"] != "suspended"]
    on_time = sum(row["state"] == "on time" for row in counted)
    parts = [f"{on_time}/{len(counted)} on time" if counted else ""]
    if suspended := len(rows or []) - len(counted):
        parts.append(f"{suspended} suspended")
    return {
        "rows": rows,
        "text": "cron unknown"
        if rows is None
        else rows and "cron " + " · ".join(filter(None, parts)),
        "problem": any(row["tone"] in ("down", "warn") for row in counted),
        "known": rows is not None and all(row["tone"] != "unknown" for row in counted),
    }


def _down_ids(rows: list[dict[str, Any]]) -> set[str]:
    """`/api/problems`' ids of the rows' targets that aren't up."""
    return {
        _problem_id("target down", row["id"], t["endpoint"])
        for row in rows
        for t in row["targets"]
        if t["health"] != "up"
    }


# kube-prometheus-stack's dashboards for what an alert's labels name: the label, the
# dashboard's UID and its variable. The first that an alert has is the one.
LABEL_DASHBOARDS = (
    ("persistentvolumeclaim", "919b92a8e8041bd567af9edab12c840c", "volume"),
    ("pod", "6581e46e4e5c7ba40a07646395ef7b23", "pod"),
    ("deployment", "a164a7f0339f99e89cea5cb47e9be617", "workload"),
    ("statefulset", "a164a7f0339f99e89cea5cb47e9be617", "workload"),
    ("daemonset", "a164a7f0339f99e89cea5cb47e9be617", "workload"),
)
NAMESPACE_PODS = "85a562078cdf77779eaa1add43ccec1e"


def _grafana(uid: str, **variables: str) -> str:
    return f"{GRAFANA}/d/{uid}?" + urlencode({f"var-{k}": v for k, v in variables.items()})


def _dashboard(a: dict[str, Any], app: str | None) -> str | None:
    """The dashboard that shows what an alert is about: its rule's own (`dashboard_url`),
    the app's SLOs', its component's (app/components.toml), or the pod's, workload's or
    volume's it names. None when there is none: a failed Job has no dashboard."""
    labels = a["labels"]
    if (a["dashboard_path"] or "").startswith("/d/"):
        return f"{GRAFANA}{a['dashboard_path']}"
    if "slo" in labels and app:
        return _grafana(f"{app}-slo", namespace=labels["namespace"])
    for component in COMPONENTS:
        if "dashboard" in component and any(fnmatchcase(a["name"], n) for n in component["alerts"]):
            return f"{GRAFANA}/d/{component['dashboard']}"
    for label, uid, variable in LABEL_DASHBOARDS:
        # On kube-state-metrics' own series `pod` is its pod, not the one the alert is about.
        if label == "pod" and labels.get("container") == "kube-state-metrics":
            continue
        if label in labels and "namespace" in labels:
            return _grafana(uid, namespace=labels["namespace"], **{variable: labels[label]})
    return None


def _reasons(
    ns: dict[str, Any],
    rows: list[dict[str, Any]],
    pods: dict[str, int] | None,
    mine: dict[str, Any],
    detail: dict[str, Any],
    memory_near: bool,
) -> list[dict[str, Any]]:
    """Why a namespace's tile is yellow, red or black, the worst first: what is wrong `now`,
    and the condition (`when`) that gives it that colour. One for every rule of _tile's mark;
    an alert is its own condition (`alert`), the rule's. `id` is the same while its numbers
    change, so a refresh keeps its details open."""
    found = []

    def add(
        tone: str, what: str, when: str, now: str = "", about: str = "", board: str | None = None
    ) -> None:
        key = hashlib.sha256(f"{when}|{about}".encode()).hexdigest()[:12]
        found.append(
            {"tone": tone, "what": what, "when": when, "now": now, "id": key, "dashboard": board}
        )

    if pods and pods["none"]:
        add(
            "fatal",
            f"{_count(pods['none'], 'workload')} with no pod ready",
            "a workload that should run has no pod ready",
            f"{pods['ready']} of {pods['desired']} pods ready here",
        )
    for row in rows:
        for t in row["targets"]:
            if t["health"] != "up":
                add(
                    "down",
                    f"{row['name']}: target {t['endpoint']} is {t['health']}",
                    "a scrape target isn't up",
                    t["error"],
                    about=f"{row['id']} {t['endpoint']}",
                )
        if row["tone"] == "warn":
            add(
                "down",
                f"{row['name']} has no targets",
                "a monitor finds nothing to scrape",
                about=row["id"],
            )
    if pods and pods["short"]:
        add(
            "warn",
            f"{pods['ready']} of {pods['desired']} pods ready",
            "a workload has been short of pods for the whole last minute",
        )
    if mine["alerting"]:
        add(
            "warn",
            f"Container restarts: {mine['restarts']}",
            "a container restarted or was OOM killed in the last hour"
            " (restarts in the 10 minutes after the node boots don't count)",
            board=_grafana(NAMESPACE_PODS, namespace=ns["name"]),
        )
    for job in detail["cron"] or []:
        if job["state"] == "failed":
            add(
                "warn",
                f"CronJob {job['name']} failed",
                "its latest Job failed",
                job["failed"],
                about=job["name"],
            )
        elif job["tone"] == "warn":
            add(
                "warn",
                f"CronJob {job['name']} is {job['state']}",
                "its last success is older than two of its intervals",
                f"last success {job['last']}, schedule {job['schedule']}",
                about=job["name"],
            )
    found += [
        {
            "tone": "warn",
            "alert": a,
            "what": a["summary"] or a["name"],
            "id": a["id"],
            "dashboard": a["dashboard"],
        }
        for a in detail["alerts"] or []
    ]
    for budget in detail["budgets"] or []:
        if budget["near"]:
            add(
                "warn",
                f"SLO {budget['name']} has {budget['left']} of its error budget left",
                f"{round(NEAR * 100)}% or less is left",
                about=budget["name"],
                board=ns["app"] and _grafana(f"{ns['app']}-slo", namespace=ns["name"]),
            )
    if memory_near:
        add(
            "warn",
            f"Memory at {detail['work']['memory']}% of its limit",
            f"a container uses {round(containers.HIGH * 100)}% of its memory limit or more",
            detail["work"]["closest"],
            board=_grafana(
                LABEL_DASHBOARDS[1][1],
                namespace=ns["name"],
                pod=detail["work"]["closest"].split("/")[0],
            ),
        )
    return found


def _tile(
    ns: dict[str, Any], rows: list[dict[str, Any]], status: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """A namespace on the Overview: its tile, marked by its worst monitor and its pods, and
    a square for each of its targets. What the page doesn't know is unknown, never healthy."""
    targets_known = all(row["tone"] != "unknown" for row in rows)
    alerts = places.alerts(_firing(status), ns["name"], rows)
    alerts_known = alerts is not None and all(row["alerts"] is not None for row in rows)
    budgets_known = all(row["slo"] is not None for row in rows)
    pods = _pods(status["replicas"], ns["name"])
    mine = containers.facts(status["containers"], ns["name"])
    cron = _cron(status["cronjobs"], ns["name"])
    word, tone = _mark(
        any(row["tone"] in ("down", "warn") for row in rows),  # a target down, or none
        any(row["alerting"] for row in rows) or mine["alerting"] or cron["problem"],
        targets_known
        and alerts_known
        and budgets_known
        and mine["tone"] != "unknown"
        and cron["known"],
        pods,
    )

    # What the Overview's details say, None where there is nothing to say.
    targets = [t for row in rows for t in row["targets"]]
    empty = sum(row["tone"] == "warn" for row in rows)
    counts = pods
    cells = {
        # An app without a monitor is said, not marked: no problem by itself (PT-360).
        "targets": (ns["owner"] == "app" and "no monitor")
        if not rows
        else f"{sum(t['health'] == 'up' for t in targets)}/{len(targets)} up"
        if targets_known
        else "unknown",
        "empty": targets_known
        and empty
        and f"{empty} {'monitor' if empty == 1 else 'monitors'} without targets",
        "pods": "unknown"
        if counts is None
        else counts != NO_PODS and f"{counts['ready']}/{counts['desired']}",
        "memory": mine["memory"],
        "cron": cron["text"] and cron["text"].removeprefix("cron "),
        "alerts": str(alerts) if alerts_known else "unknown",
    }
    # Why a row is Down or Alert, for the Overview's list of what needs you.
    why = []
    if not_up := sum(t["health"] != "up" for t in targets):
        why.append(f"{not_up} of {len(targets)} targets not up")
    if cells["empty"]:
        why.append(cells["empty"])
    if counts and counts["none"]:
        why.append("a workload has no pod ready")
    elif counts and counts["short"]:
        why.append(f"pods {counts['ready']}/{counts['desired']} ready")
    if mine["alerting"]:
        why.append(f"restarts {mine['restarts']}")
    why += [
        f"CronJob {row['name']} {row['state']}"
        for row in cron["rows"] or []
        if row["tone"] in ("down", "warn") and row["state"] != "suspended"
    ]
    names = sorted({a["name"] for row in rows for a in row["alerts"] or [] if not a["dim"]})
    if names:
        why.append("firing " + ", ".join(names))
    spent = {
        row["slo"]["name"]: row["slo"]["left"]
        for row in rows
        if row["slo"] and row["slo"].get("spent")
    }
    why += [f"SLO {name} budget at {left}" for name, left in sorted(spent.items())]
    # The same reasons for app/groups.py: the problems of `/api/problems`, by id, and whether
    # there is one that no cause explains: it isn't in that list, or is a CronJob.
    problem_ids = _down_ids(rows)
    problem_ids |= {a["id"] for row in rows for a in row["alerts"] or [] if not a["dim"]}
    if counts and (counts["none"] or counts["short"]):
        problem_ids.add(_problem_id("replicas", ns["name"]))
    monitors = f"/monitors?q={quote(ns['name'])}"
    detail = _detail(ns, rows, status, monitors, now)
    detail["cron"] = cron["rows"]
    detail["work"] = {
        "pods": cells["pods"],  # ready of desired
        "restarts": mine["restarts"],
        **detail["work"],
    }
    # The tile itself shows only its name and a colour: black for a workload with no pod ready,
    # and yellow also for what isn't the namespace's state: an alert that is only in it, and a
    # budget or memory near its limit. Its word is hovered or read aloud.
    used = ((status["containers"] or {}).get("namespaces", {}).get(ns["name"]) or {}).get("memory")
    memory_near = bool(used and used["used"] >= containers.HIGH)
    near = memory_near or any(b["near"] for b in detail["budgets"] or [])
    mark = {"word": word, "tone": tone}
    if counts and counts["none"]:
        mark = {"word": "Down, no pod ready", "tone": "fatal"}
    elif tone in ("ok", "unknown") and alerts:
        mark = {"word": "Alert", "tone": "warn"}
    elif tone in ("ok", "unknown") and near:
        mark = {"word": "Near a limit", "tone": "warn"}
    detail["reasons"] = _reasons(ns, rows, counts, mine, detail, memory_near)
    return {
        "detail": detail,
        "name": ns["name"],
        "owner": ns["owner"],
        "app": ns["app"],
        "word": word,
        "tone": tone,
        "cells": cells,
        "mark": mark,
        "why": why,
        "problem_ids": problem_ids,
        "other": bool(cells["empty"] or mine["alerting"] or cron["problem"] or spent),
        "href": f"#d-{ns['name']}",
        # None: unknown, Prometheus never said which targets there are.
        "squares": [
            _square(row, t, f"{monitors}#{row['id']}")  # its monitor, on the Monitors tab
            for row in rows
            for t in row["targets"]
        ]
        if targets_known
        else None,
    }


def _held(seconds: int) -> str:
    return f"{seconds // 60} min" if seconds >= 120 else f"{seconds} s"


def _alert(a: dict[str, Any], now: datetime, app: str | None = None) -> dict[str, Any]:
    """A firing alert, as a namespace's or a component's details list it."""
    return {
        "name": a["name"],
        "severity": a["severity"],
        "summary": a["summary"],
        "description": a["description"],
        "since": _ago(a["active_at"], now),
        "value": a["value"],
        "condition": a["condition"],
        "left_out": a["left_out"],
        "held": a["held_seconds"] and _held(int(a["held_seconds"])),
        "href": PROMETHEUS + a["prometheus_path"],
        "id": _alert_id(a["labels"]),
        "dashboard": _dashboard(a, app),
        # A link only if it is a web address: an annotation can hold anything.
        "runbook": a["runbook_url"]
        if (a["runbook_url"] or "").startswith(("https://", "http://"))
        else None,
    }


def _detail(
    ns: dict[str, Any],
    rows: list[dict[str, Any]],
    status: dict[str, Any],
    monitors: str,
    now: datetime,
) -> dict[str, Any]:
    """What a namespace's tile opens on the Overview (PT-394): its alerts, its containers'
    memory, each of its SLOs' budget, its monitors and its links. None: unknown; an empty
    list: none. _tile adds its pods, restarts and CronJobs."""
    name = ns["name"]
    alerts = None
    if all(row["alerts"] is not None for row in rows):
        about = places.about(_firing(status), name, rows)
        alerts = about and [_alert(a, now, ns["app"]) for a in about]
    budgets = None
    if all(row["slo"] is not None for row in rows):
        found = {
            b["slo"]: b
            for n in status["namespaces"] or []
            for m in n["monitors"]
            for b in (m["slo"] or {}).get("budgets", [])
            if b["namespace"] == name
        }
        budgets = [
            {
                "name": slo,
                # None: too few requests in the SLO's window to count a budget over.
                "left": None if b["remaining"] is None else _percent(b["remaining"]),
                "width": round(min(max(b["remaining"] or 0, 0), 1) * 100),
                "spent": b["remaining"] is not None and b["remaining"] <= 0,
                "near": b["remaining"] is not None and b["remaining"] <= NEAR,
            }
            for slo, b in sorted(found.items())
        ]
    containers = status["containers"]
    memory = containers and containers["namespaces"].get(name, {}).get("memory")
    links = {
        "Dashboard": f"{GRAFANA}/dashboards?query={quote(ns['app'] or name)}",
        "Logs": logs_url([name]),
        "Logs by level and message": f"{GRAFANA}/d/logs?var-namespace={quote(name)}",
        "Alerts": f"{PROMETHEUS}/query?g0.tab=table&g0.expr="
        + quote(f'ALERTS{{namespace="{name}"}}'),
        # Of a monitor that lives here: one that only scrapes here is another Application's.
        "Argo CD": next(
            (row["links"]["Argo CD"] for row in rows if row["id"].split("/")[1] == name), None
        ),
        "All its monitors": monitors,
    }
    return {
        "alerts": alerts,
        "work": {
            "memory": "unknown" if containers is None else memory and round(memory["used"] * 100),
            "closest": memory["container"] if memory else None,
        },
        "budgets": budgets,
        "monitors": [
            {
                "name": row["name"],
                "kind": row["kind"],
                "href": f"{monitors}#{row['id']}",
                "status": row["status"],
                "tone": row["tone"],
                "slowest": row["slowest"],
            }
            for row in rows
        ],
        "links": {text: href for text, href in links.items() if href},
    }


def _monitor(row_id: str) -> str:
    """A monitor (Kind/namespace/name), picked on the Monitors tab."""
    return f"/monitors?q={quote(row_id.split('/')[1])}#{row_id}"


def _square(row: dict[str, Any], target: dict[str, Any], href: str) -> dict[str, Any]:
    health = target["health"]
    return {
        "label": f"{row['name']} · {target['endpoint']} · {health}",
        # Prometheus's own "unknown": a target it hasn't scraped yet.
        "health": health if health in ("up", "down") else "unknown",
        "href": href,
    }


def _component(
    component: dict[str, Any],
    rows: list[dict[str, Any]],
    firing: list[dict[str, Any]] | None,
    now: datetime,
) -> dict[str, Any]:
    """A platform component (app/components.py), as its details show it (PT-421): its monitors'
    rows by their Kind/namespace/name, the firing alerts with one of its names, its signal."""
    mine = [row for row in rows if any(fnmatchcase(row["id"], m) for m in component["monitors"])]
    missing = [
        m for m in component["monitors"] if not any(fnmatchcase(row["id"], m) for row in rows)
    ]
    alerts = firing and [
        _alert(alert, now)
        for alert in firing
        if any(fnmatchcase(alert["name"], name) for name in component["alerts"])
    ]
    targets_known = all(row["tone"] != "unknown" for row in mine)
    reading = component["reading"]
    word, tone = _mark(
        bool(missing) or any(row["tone"] in ("down", "warn") for row in mine),
        bool(alerts),
        targets_known and alerts is not None and reading["error"] is None,
    )
    targets = [t for row in mine for t in row["targets"]]
    why = [f"monitor {m} not found" for m in missing]
    if not_up := sum(t["health"] != "up" for t in targets):
        why.append(f"{not_up} of {len(targets)} targets not up")
    if empty := sum(row["tone"] == "warn" for row in mine):
        why.append(f"{empty} {'monitor' if empty == 1 else 'monitors'} without targets")
    if alerts:
        why.append("firing " + ", ".join(sorted({a["name"] for a in alerts})))
    return {
        "name": component["name"],
        "href": "#c-" + re.sub(r"\W+", "-", component["name"].lower()),
        "group": component["group"],
        "monitors": [
            {
                "name": row["name"],
                "kind": row["kind"],
                "status": row["status"],
                "href": _monitor(row["id"]),
                "squares": [_square(row, t, _monitor(row["id"])) for t in row["targets"]],
            }
            for row in mine
        ],
        "why": why,
        "problem_ids": _down_ids(mine) | {a["id"] for a in alerts or []},  # as in _tile
        "other": bool(missing or empty),
        "word": word,
        "tone": tone,
        "targets": f"{sum(t['health'] == 'up' for t in targets)}/{len(targets)} up"
        if targets_known
        else "targets unknown",
        "missing": missing,
        "alerts": alerts,
        "signal": reading["text"],
        "error": reading["error"],
        "dashboard": f"{GRAFANA}/d/{component['dashboard']}" if "dashboard" in component else None,
    }


def _firing(status: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Every alert firing, once: the monitors' rows share the ones of their namespace.
    None: unknown."""
    if status["unattached"] is None:
        return None
    alerts = [a for ns in status["namespaces"] for m in ns["monitors"] for a in m["alerts"]]
    return list(
        {tuple(sorted(a["labels"].items())): a for a in alerts + status["unattached"]}.values()
    )


def _problem_id(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def _alert_id(labels: dict[str, str]) -> str:
    return _problem_id("alert", *(f"{k}={v}" for k, v in sorted(labels.items())))


def _problems(
    namespaces: list[tuple[dict[str, Any], list[dict[str, Any]]]],
    status: dict[str, Any],
    firing: list[dict[str, Any]] | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """`/api/problems` (PT-226), from the same rows, pods, CronJobs and alerts the Overview
    marks: every firing alert, every target that isn't up, every namespace whose pods are
    short or have none ready, every CronJob late or failed. Oldest first."""
    found = [
        {
            "id": _alert_id(a["labels"]),
            "kind": "alert",
            "namespace": a["labels"].get("namespace"),
            "name": a["name"],
            # Argo CD's alerts have no namespace; their `name` label is the Application
            # (PT-242). Other alerts' `name` (a Certificate's, a Rollout's) is not.
            "application": a["labels"].get("name") if a["name"].startswith("ArgoCD") else None,
            "labels": a["labels"],  # the on-call check's `alone_if` reads them (PT-323)
            "severity": a["severity"],
            "since": datetime.fromisoformat(a["active_at"]).isoformat(timespec="seconds"),
            "runbook": (a["runbook_url"] or "").partition(RUNBOOK)[2] or None,
        }
        for a in firing or []
    ]
    seen: list[tuple[tuple[str, ...], str, str, str]] = []  # no start time of their own: _SEEN
    for ns, rows in namespaces:
        for row in rows:
            seen += [
                (("target down", row["id"], t["endpoint"]), ns["name"], row["name"], "critical")
                for t in row["targets"]
                if t["health"] != "up"
            ]
        pods = _pods(status["replicas"], ns["name"])
        if pods and (pods["none"] or pods["short"]):
            severity = "critical" if pods["none"] else "warning"
            seen.append((("replicas", ns["name"]), ns["name"], "pods", severity))
        seen += [
            (("CronJob", ns["name"], c["name"]), ns["name"], c["name"], SEVERITY[c["tone"]])
            for c in _cron(status["cronjobs"], ns["name"])["rows"] or []
            if c["state"] != "suspended" and c["tone"] in SEVERITY
        ]
    for key, namespace, name, severity in seen:
        problem_id = _problem_id(*key)
        found.append(
            {
                "id": problem_id,
                "kind": key[0],
                "namespace": namespace,
                "name": name,
                "application": None,
                "labels": None,
                "severity": severity,
                "since": _SEEN.setdefault(problem_id, now.isoformat(timespec="seconds")),
                "runbook": None,
            }
        )
    if not missing(status):  # a source that didn't answer isn't a problem resolved
        for gone in _SEEN.keys() - {p["id"] for p in found}:
            del _SEEN[gone]
    return sorted(found, key=lambda p: (p["since"], p["id"]))


def missing(status: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The sources `/api/problems` needs that didn't answer their last read: without one,
    the list would leave out what it can't see, and an empty list says nothing is wrong."""
    return {
        name: status["sources"][name]
        for name in PROBLEM_SOURCES
        if status["sources"][name]["stale"]
    }


def as_of(status: dict[str, Any]) -> str:
    """When the oldest answer among `/api/problems`' sources was read, none being `missing`."""
    return min(str(status["sources"][name]["as_of"]) for name in PROBLEM_SOURCES)


def problems(model: dict[str, Any], status: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    """`/api/problems`: the list the Overview shows (`_problems`)."""
    return _problems(_namespaces(model, status, now, placed=True), status, _firing(status), now)


def overview(
    model: dict[str, Any],
    status: dict[str, Any],
    components: list[dict[str, Any]],
    now: datetime,
    past: bool = False,
    requests: dict[str, Any] | None = None,
    profiles: dict[str, Any] | None = None,
    labels: dict[str, dict[str, str]] | None = None,
    group: str = "",
) -> dict[str, Any]:
    """The Overview tab: every namespace as a tile that opens its details, by name, or in
    boxes by `group` (GROUP_BY), and the platform's components, whose names open theirs.
    `past`: `now` is a past moment, whose problems aren't `/api/problems`' (and would change
    when those were first seen).
    `requests`: app/failed.py's answer, None: unknown. `profiles`: app/profile.py's, the same.
    `labels`: each namespace's, None: the Kubernetes API never answered."""
    namespaces = _namespaces(model, status, now, placed=True)
    every = [row for _, rows in _namespaces(model, status, now) for row in rows]
    firing = _firing(status)
    tiles = [_tile(ns, rows, status, now) for ns, rows in namespaces]
    if past:  # Prometheus keeps no scrape's duration: unknown, not 0 ms
        for tile in tiles:
            for monitor in tile["detail"]["monitors"]:
                monitor["slowest"] = None
    for tile in tiles:
        _failed(tile["detail"], tile["name"], requests)
    for (ns, _), tile in zip(namespaces, tiles, strict=True):
        _profile(
            tile["detail"],
            ns,
            None if labels is None else labels.get(ns["name"], {}),
            profiles,
            now,
        )
        tile["detail"]["behind_staging"] = _behind_staging(ns["name"], labels or {}, profiles)
    lines = [_component(c, every, firing, now) for c in components]
    group = group if group in GROUP_BY else ""
    at = now.isoformat() if past else None
    named = _named(tiles)
    boxes = None  # one list
    if group == "status":
        boxes = _statuses(named)
    elif group == "app":
        boxes = _apps(named, lines)
    elif group == "environment":
        boxes = _environments(named, labels)
    elif group == "project":
        boxes = _projects(named, profiles)
    return {
        **_shell(model, status, every),
        "tab": "overview",
        "near": round(NEAR * 100),
        "high": round(containers.HIGH * 100),
        "verdict": _verdict(tiles, lines),
        "api_problems": [] if past else _problems(namespaces, status, firing, now),
        "namespaces": named,
        "boxes": boxes,
        "components": [
            line | {"namespaces": box["namespaces"]}
            for box in _platform([t for t in named if t["owner"] == "platform"], lines)
            for line in box["components"]
        ],
        "projects_unknown": group == "project" and boxes is None,
        "chips": [
            {"label": label, "on": group == key, "href": _address(key, at)}
            for key, label in GROUP_BY.items()
        ],
        "cluster": _cluster(profiles),
    }


def _box(title: str, namespaces: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    """A box of the Overview's tiles, marked by the worst of them and of its components'
    states (`more`, with what else its heading has)."""
    components = more.get("components", [])
    worst = min([tile["mark"] for tile in namespaces] + components, key=_badness)
    return {
        "title": title,
        "word": worst["word"],
        "tone": "down" if worst["tone"] == "fatal" else worst["tone"],
        "namespaces": namespaces,
        "components": components,
        **more,
    }


def _badness(mark: dict[str, Any]) -> tuple[int, bool]:
    """The worst first; an alert before a limit that is only near."""
    return WORST.index(mark["tone"]), mark["word"] == "Near a limit"


def _by(
    tiles: list[dict[str, Any]], title: Callable[[dict[str, Any]], str]
) -> dict[str, list[dict[str, Any]]]:
    """The tiles by what `title` says of each, in the order first met."""
    found: dict[str, list[dict[str, Any]]] = {}
    for tile in tiles:
        found.setdefault(title(tile), []).append(tile)
    return found


def _statuses(tiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A box per state, the worst first; no pod ready is Down too."""
    worst = sorted(tiles, key=lambda tile: _badness(tile["mark"]))
    states = _by(worst, lambda tile: tile["mark"]["word"].removesuffix(", no pod ready"))
    # The title is the state: no word beside it.
    return [_box(state, _named(mine)) | {"word": None} for state, mine in states.items()]


def _apps(tiles: list[dict[str, Any]], lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A box per app, by name, then the platform's."""
    apps = _by([t for t in tiles if t["owner"] == "app"], lambda tile: tile["app"])
    return [_box(app, apps[app], app=True) for app in sorted(apps)] + _platform(
        [t for t in tiles if t["owner"] == "platform"], lines
    )


def _platform(tiles: list[dict[str, Any]], lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The platform's boxes (PT-418), one per group of app/components.toml that has anything:
    its components and its namespaces' tiles."""
    mine = _by(
        tiles,
        lambda tile: next(
            group["name"]
            for group in GROUPS
            if any(fnmatchcase(tile["name"], name) for name in group["namespaces"])
        ),
    )
    boxes = []
    for group in GROUPS:
        namespaces = mine.get(group["name"], [])
        components = [line for line in lines if line["group"] == group["name"]]
        if namespaces or components:
            boxes.append(_box(group["name"], namespaces, components=components))
    return boxes


def _environments(
    tiles: list[dict[str, Any]], labels: dict[str, dict[str, str]] | None
) -> list[dict[str, Any]]:
    """A box per environment, prod first, by the namespaces' label. The platform's namespaces
    have none, and are last."""

    def environment(tile: dict[str, Any]) -> str:
        none = "platform" if tile["owner"] == "platform" else "No environment"
        return (labels or {}).get(tile["name"], {}).get(status.ENV_LABEL, none)

    found = _by(tiles, environment)
    first, last = ("prod", "staging", "ops"), ("No environment", "platform")
    return [
        _box(env, found[env])
        for env in sorted(
            found, key=lambda e: (e in last, first.index(e) if e in first else len(first), e)
        )
    ]


def _projects(
    tiles: list[dict[str, Any]], profiles: dict[str, Any] | None
) -> list[dict[str, Any]] | None:
    """A box per Argo CD project (PT-407), by name, then the namespaces no Application deploys
    into. A namespace is in the project with the most Applications deploying into it, and one
    whose Applications name no project is under "Project unknown", not "No Argo CD project".
    None: Prometheus didn't answer or has no Argo CD metrics, so none is said to have no
    project."""
    found = None if profiles is None else profiles["namespaces"]
    if found is None or not any("applications" in n for n in found.values()):
        return None
    projects: dict[str | None, list[dict[str, Any]]] = {}
    for tile in tiles:
        # "": an Application deploys there and its project label is missing, so unknown.
        count = Counter(a["project"] for a in found.get(tile["name"], {}).get("applications", []))
        if len(count) > 1:
            count.pop("", None)
        project = min(count, key=lambda p: (-count[p], p), default=None)
        projects.setdefault(project, []).append(tile)
    return [
        _box(
            "No Argo CD project" if project is None else project or "Project unknown",
            projects[project],
            link=f"{ARGOCD}/settings/projects/{quote(project)}" if project else None,
        )
        for project in sorted(projects, key=lambda p: (not p, p is None, p or ""))
    ]


def _named(tiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(tiles, key=lambda tile: tile["name"])


def _address(group: str, at: str | None) -> str:
    """The Overview grouped by `group`, at the same moment."""
    query = {k: v for k, v in (("at", at), ("group", group)) if v}
    return "/" + "?" * bool(query) + urlencode(query)


def _cluster(profiles: dict[str, Any] | None) -> list[tuple[str, str]]:
    """The cluster's two facts on the Overview's summary (PT-401), each a figure and what it
    is: how long until its first certificate expires and how full its fullest node's memory
    is. Unknown when Prometheus didn't answer or has no series: neither is 0."""
    found = (profiles or {}).get("cluster", {})
    seconds, memory = found.get("certificate"), found.get("memory")
    if seconds is None:
        certificate = ("?", "first certificate's expiry unknown")
    elif seconds < 0:
        ago = _count(int(-seconds // DAY), "day")
        certificate = ("expired", f"a certificate, {ago} ago")
    elif seconds < DAY:
        certificate = ("under a day", "until the first certificate expires")
    else:
        certificate = (_count(int(seconds // DAY), "day"), "until the first certificate expires")
    return [
        certificate,
        ("?", "node memory unknown")
        if memory is None
        else (f"{memory * 100:.0f}%", "of the fullest node's memory used"),
    ]


def _failed(detail: dict[str, Any], name: str, requests: dict[str, Any] | None) -> None:
    """Adds to a namespace's details its 5xx answers by route (`failed`; None: unknown,
    False: it exports no request metrics) and each budget's `objective` (None: unknown)."""
    mine = requests and requests["namespaces"].get(name, False)
    detail["failed"] = mine and {"windows": list(failed.WINDOWS), **mine}
    for budget in detail["budgets"] or []:
        objective = requests and requests["objectives"].get(budget["name"])
        budget["objective"] = objective and f"{objective * 100:g}%"


PSA_LABEL = "pod-security.kubernetes.io/enforce"
DAY = 86400
LINE_BOX = (240, 34)  # the day's line, in its drawing's own units
LINE_GAP = 2700  # seconds: steps further apart weren't scraped between, and aren't joined


def _number(n: float) -> str:
    return f"{n:.1f}" if 0 < n < 10 else f"{n:.0f}"


def _duration(seconds: float) -> str:
    return f"{seconds:.1f} s" if seconds >= 1 else f"{max(round(seconds * 1000), 1)} ms"


def _line(points: list[list[float]], now: datetime) -> list[str]:
    """The day's requests a minute as polylines' points, a polyline for each run of steps
    Prometheus has: left is 24 hours before `now`, the top the day's most."""
    width, height = LINE_BOX
    top = max(n for _, n in points) or 1
    runs: list[list[str]] = []
    last = None
    for when, n in points:
        if last is None or when - last > LINE_GAP:
            runs.append([])
        x = width * (1 - (now.timestamp() - when) / DAY)
        runs[-1].append(f"{min(max(x, 0), width):.0f},{height - 2 - (height - 4) * n / top:.1f}")
        last = when
    # A run of one step has no segment to draw: said twice, its round ends make it a dot.
    return [" ".join(run * 2 if len(run) == 1 else run) for run in runs]


def _published(where: str) -> str | None:
    """The page for a repository or a published image or chart, named without its scheme:
    GitHub's own for `github.com/<owner>/<repo>`, and the package's for `ghcr.io/<owner>/<name>`
    (GitHub sends that address on to the repository the package belongs to). None for
    any other registry: its page isn't guessed."""
    host, _, rest = where.partition("/")
    owner, _, name = rest.partition("/")
    if not name:
        return None
    if host == "github.com":
        return f"https://{where}"
    if host == "ghcr.io":
        return f"https://github.com/orgs/{owner}/packages/container/package/{quote(name, safe='')}"
    return None


def _behind_staging(
    name: str, labels: dict[str, dict[str, str]], profiles: dict[str, Any] | None
) -> bool:
    """Whether a prod namespace runs other images than its app's staging: prod waits for a
    promote, or one is in progress. False too when either side's images are unknown."""
    mine = labels.get(name, {})
    if profiles is None or mine.get(status.ENV_LABEL) != "prod":
        return False
    staging = mine | {status.ENV_LABEL: "staging"}
    keys = (monitors.APP_LABEL, status.ENV_LABEL)
    images = [profiles["namespaces"].get(name, {}).get("images")] + [
        profiles["namespaces"].get(other, {}).get("images")
        for other, theirs in labels.items()
        if all(theirs.get(key) == staging.get(key) for key in keys)
    ]
    return len(images) == 2 and None not in images and images[0] != images[1]


def _profile(
    detail: dict[str, Any],
    ns: dict[str, Any],
    labels: dict[str, str] | None,
    found: dict[str, Any] | None,
    now: datetime,
) -> None:
    """Adds to a namespace's details what app/profile.py knows of it (PT-401): `facts`, the
    strip that says what the namespace is, three groups of the same three rows whichever
    namespace is open; `requests` (None: unknown, False: it exports no request metrics);
    and its work's CPU, scaling and database. `found` None: Prometheus didn't answer, and
    what it would have said is unknown; `labels` None: the Kubernetes API never did.

    Prometheus answering without a source's series is unknown too, never "none":
    kube-state-metrics has every namespace's creation, so a namespace without it has none of
    what else it says (policies, budgets, images, requested CPU); and with no Argo CD
    Application in any namespace, its metrics aren't there."""
    mine = None if found is None else found["namespaces"].get(ns["name"], {})
    unknown = "unknown"
    counted = mine is not None and "created" in mine  # kube-state-metrics knows of it
    argo = found is not None and any("applications" in n for n in found["namespaces"].values())

    def fact(key: str, text: Callable[[float], str], none: str) -> str:
        if mine is None or not counted:
            return unknown
        return text(mine[key]) if key in mine else none

    applications = mine.get("applications", []) if mine is not None and argo else None
    # Where a row's value leads (PT-406). One that can't be worked out has none: never a guess.
    links: dict[str, str | None] = {}
    if applications is None:
        project = state = source = unknown
    elif not applications:
        project = state = source = "none"
    else:
        projects = sorted({a["project"] for a in applications})
        project = ", ".join(projects) + (
            "" if len(applications) == 1 else f" ({len(applications)} Applications)"
        )
        off = [a for a in applications if (a["sync"], a["health"]) != ("Synced", "Healthy")]
        state = (
            "Synced and Healthy"
            if not off
            else ", ".join(f"{a['name']} {a['sync']} {a['health']}" for a in off)
        )
        sources = sorted({a["repo"].split("://", 1)[-1].removesuffix(".git") for a in applications})
        source = sources[0] + ("" if len(sources) == 1 else f" and {len(sources) - 1} more")
        its = quote(projects[0]) if len(projects) == 1 else ""  # a label can be missing: ""
        one = quote(applications[0]["name"]) if len(applications) == 1 else ""
        links = {
            "Argo CD": f"{ARGOCD}/settings/projects/{its}" if its else None,
            "state": f"{ARGOCD}/applications/argocd/{one}"
            if one
            else f"{ARGOCD}/applications?proj={its}"
            if its and len(applications) > 1
            else None,
            "source": _published(sources[0]) if len(sources) == 1 else None,
        }
    # The image's package, when every image it runs is from the one repository.
    repositories = (mine or {}).get("repositories", [])
    named = len(set(repositories)) == 1 and len(repositories) == len((mine or {}).get("images", []))
    links["image"] = _published(repositories[0]) if named and counted else None
    env = (labels or {}).get(status.ENV_LABEL)
    detail["facts"] = [
        {
            "title": "What it is",
            "links": links,
            "rows": {
                "app": ns["app"] or "none: a platform namespace",
                "environment": env or "none",
                "age": fact(
                    "created", lambda t: _count(int((now.timestamp() - t) // DAY), "day"), unknown
                ),
                "image": ", ".join(mine.get("images", [])) or "none of its own"
                if mine is not None and counted
                else unknown,
            },
        },
        {
            "title": "Where it comes from",
            "links": links,
            "rows": {"Argo CD": project, "state": state, "source": source},
        },
        {
            "title": "Guardrails",
            "links": {},
            "rows": {
                "pods run": unknown if labels is None else labels.get(PSA_LABEL, "no level set"),
                "network": fact(
                    "policies", lambda n: f"{n:.0f} {'policy' if n == 1 else 'policies'}", "none"
                ),
                "disruption": fact(
                    "disruptions", lambda n: f"{_count(int(n), 'pod')} may go down", "no budget"
                ),
            },
        },
    ]
    if mine is None:
        detail["requests"] = None
    elif not {"rate", "half", "line"} & set(mine):
        detail["requests"] = False
    else:
        timed = "half" in mine and "most" in mine
        detail["requests"] = {
            # None: its pods weren't scraped in the 5 minutes the rate is counted over.
            "rate": _number(mine["rate"]) if "rate" in mine else None,
            "half": timed and _duration(mine["half"]),
            "most": timed and _duration(mine["most"]),
            # Why there is no speed: no request in its hour, or the app doesn't time them.
            # Never 0 ms.
            "quiet": mine.get("rate") == 0,
            "lines": _line(mine["line"], now) if mine.get("line") else [],
            "box": "0 0 {} {}".format(*LINE_BOX),
        }
    work = detail["work"]
    work["cpu"] = None
    if mine is None:
        work["cpu"] = unknown
    elif "cpu" in mine:
        requested = mine.get("cpu_requested")
        work["cpu"] = {
            "used": f"{mine['cpu']:.2f} cores",
            "width": round(min(mine["cpu"] / requested, 1) * 100) if requested else None,
            "note": f"of {requested:.2f} requested"
            if requested
            else "nothing requested"
            if counted
            else "requested unknown",
        }
    work["scale"] = (
        mine
        and "scale_min" in mine
        and "scale_max" in mine
        and f"{mine['scale_min']:.0f} to {mine['scale_max']:.0f} pods"
    ) or None
    work["database"] = (
        mine
        and "connections" in mine
        and f"{_count(int(mine['connections']), 'connection')}"
        + (f", lag {mine['lag']:.0f} s" if "lag" in mine else "")
    ) or None


def _count(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _verdict(tiles: list[dict[str, Any]], lines: list[dict[str, Any]]) -> dict[str, Any]:
    """The top of the Overview: one sentence on what needs you, the namespaces and
    components that are Down or Alert (Down first) and why, and the rest by name.
    Each one's name opens its details."""
    items = [{**t, "kind": "namespace"} for t in tiles] + [
        {**c, "kind": "platform component"} for c in lines
    ]
    needs = sorted(
        (item for item in items if item["tone"] in ("down", "warn")),
        key=lambda item: item["tone"] != "down",
    )
    unknown = [item for item in items if item["tone"] == "unknown"]
    parts = [
        _count(n, kind)
        for kind in ("namespace", "platform component")
        if (n := sum(item["kind"] == kind for item in needs))
    ]
    if needs:
        headline = f"{' and '.join(parts)} {'needs' if len(needs) == 1 else 'need'} you."
    elif unknown:
        verb = "is" if len(unknown) == 1 else "are"
        headline = (
            "Nothing is failing that this page can see, but "
            f"{_count(len(unknown), 'part')} {verb} unknown."
        )
    else:
        headline = "Nothing needs you: every namespace and platform component is healthy."
    return {
        "tone": needs[0]["tone"] if needs else "unknown" if unknown else "ok",
        "headline": headline,
        "needs": needs,
        "unknown": unknown,
    }


def verdict(
    model: dict[str, Any],
    status: dict[str, Any],
    components: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """The Overview's verdict, for the other tabs' title and icon (templates/base.html)."""
    namespaces = _namespaces(model, status, now, placed=True)
    every = [row for _, rows in _namespaces(model, status, now) for row in rows]
    firing = _firing(status)
    return _verdict(
        [_tile(ns, rows, status, now) for ns, rows in namespaces],
        [_component(c, every, firing, now) for c in components],
    )


def graph(model: dict[str, Any], status: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The Graph tab's shell (its drawing is app/graph.py's)."""
    every = [row for _, rows in _namespaces(model, status, now) for row in rows]
    return {**_shell(model, status, every), "tab": "graph"}


def skills(model: dict[str, Any], status: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The Skills tab's shell (its lanes and cards are app/skills.py's)."""
    every = [row for _, rows in _namespaces(model, status, now) for row in rows]
    return {**_shell(model, status, every), "tab": "skills"}


def radar(model: dict[str, Any], status: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The Radar tab's shell (its scores are app/radar.py's)."""
    every = [row for _, rows in _namespaces(model, status, now) for row in rows]
    return {**_shell(model, status, every), "tab": "radar"}


def learn(model: dict[str, Any], status: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The Learn tab's shell (its stages are fixed text, in templates/learn.html)."""
    every = [row for _, rows in _namespaces(model, status, now) for row in rows]
    return {**_shell(model, status, every), "tab": "learn"}
