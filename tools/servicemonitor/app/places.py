"""Where a scrape target is (PT-361): the namespace it runs in, by its `namespace` label,
not its monitor's (a monitor in argocd scrapes Kyverno). The Overview's rows and
`/api/problems` go by it; the Monitors tab groups by monitor.

A front-door probe's target is a hostname, which runs in no namespace: it is the front
door's, so it goes where the front door's proxies run, and so does an alert on its job.
"""

from typing import Any

from app import status

FRONT_DOOR = "envoy-gateway-system"


def _place(labels: dict[str, Any]) -> str | None:
    """Of a target or an alert, by its `job` and `namespace`."""
    return FRONT_DOOR if labels.get("job") == "front-door" else labels.get("namespace")


def of(namespace: str, monitor: dict[str, Any]) -> list[str]:
    """The namespaces a monitor's targets are in. One without targets, or with unknown ones,
    is in the one namespace it selects, else in its own (`namespace`); a front-door probe,
    the front door's."""
    if monitor["targets"]:
        return sorted({_place(t) or namespace for t in monitor["targets"]})
    if monitor["kind"] == "Probe" and monitor["name"].startswith("front-door-"):
        return [FRONT_DOOR]
    selected = monitor["namespaces"] or []
    return selected if len(selected) == 1 else [namespace]


def split(
    namespace: str, monitor: dict[str, Any], state: dict[str, Any]
) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """A monitor of `namespace` and its state (app/status.py's), once per place: with that
    place's targets, alerts and budgets only."""
    found = []
    for place in of(namespace, monitor):
        targets = monitor["targets"] and [
            t for t in monitor["targets"] if (_place(t) or namespace) == place
        ]
        its = dict(state)
        if state.get("alerts"):
            jobs = {t["job"] for t in targets or []}  # for an alert that names no namespace
            its["alerts"] = [
                a
                for a in state["alerts"]
                if (_place(a["labels"]) or (a["labels"].get("job") in jobs and place)) == place
            ]
        if state.get("slo"):
            budgets = [b for b in state["slo"]["budgets"] if b["namespace"] == place]
            its["slo"] = {**state["slo"], "budgets": budgets, "lowest": status.lowest(budgets)}
        found.append((place, {**monitor, "targets": targets}, its))
    return found


def about(
    firing: list[dict[str, Any]] | None, namespace: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]] | None:
    """The alerts firing about `namespace`, or on a job its `rows` scrape. None: unknown."""
    if firing is None:
        return None
    on_rows = {tuple(sorted(a["labels"].items())) for row in rows for a in row["alerts"] or []}
    return [
        a
        for a in firing
        if _place(a["labels"]) == namespace or tuple(sorted(a["labels"].items())) in on_rows
    ]


def alerts(
    firing: list[dict[str, Any]] | None, namespace: str, rows: list[dict[str, Any]]
) -> int | None:
    """How many alerts `about` finds. None: unknown."""
    found = about(firing, namespace, rows)
    return None if found is None else len(found)
