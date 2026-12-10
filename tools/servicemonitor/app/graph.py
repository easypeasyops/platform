"""The Graph tab (PT-125): how the cluster fits together, from nineteen Prometheus queries.

* The entry point: every LoadBalancer Service and the address its load balancer gave it
  (kube-state-metrics: an `ip`, or a `hostname` on a cloud that hands out names), the front
  door first. On kind that address is on Docker's network, so a kind node (its provider ID)
  adds where the laptop reaches it: scripts/cluster.sh's FRONT_DOOR_PORTS, kept the same here.
* The request path: the front door to each HTTPRoute, read from the objects themselves
  (kube-state-metrics' custom resource state, deploy/kind/monitoring-values.yaml: its
  hostnames and its first rule's backend Services, PT-129), so a route with no traffic
  shows too. Each with its requests per second, their 5xx share and their p95 latency
  over 5 minutes (Envoy names its clusters `httproute/<namespace>/<route>/rule/<n>`), to
  its backend Services and their ready pods (EndpointSlices). A route is as bad as the
  worst of its 5xx (warn), the lowest SLO error budget its namespace has left
  (app/status.py's BUDGET: below 25% warn, below 0 down), and Envoy's healthy endpoints
  for it (none: down): a route can be slow without failing, and that spends a latency
  budget.
  A route links to its SLO dashboard in Grafana (PT-131), the service chart's
  `<app>-slo`, when Prometheus has its release's SLO rules (gen_slo_rules.py's groups
  `slo-*`, from the Prometheus Operator's file `<namespace>-<release>-slo-<uid>.yaml`).
  The chart names the route after the release, and every app's release is its name; a
  route with no SLO rules links to the front door's dashboard, which has every route. A
  namespace links to its last hour of logs, as the Monitors tab does.
* The nodes: each one's pods, by namespace and workload (a ReplicaSet's pods under its
  Deployment or Rollout), its memory (PT-130: used, requested by running pods, against
  allocatable), and the API server the cluster reports.

Like app/environments.py, there is no last good answer: a query that fails leaves what it
says unknown, with the error. A pod is ready, completed (a Job's), failed, or not ready.
"""

import asyncio
import math
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app import monitors, pages, refresh, status, upstream

FRONT_DOOR = ("envoy-gateway-system", "front-door")  # deploy/kind/gateway/gateway.yaml's EnvoyProxy
LAPTOP_PORTS = (("8080", "80", "apps"), ("8090", "8081", "tools"))  # cluster.sh FRONT_DOOR_PORTS
QUERIES = {
    "balancers": "max by (namespace, service, ip, hostname) "
    "(kube_service_status_load_balancer_ingress)",
    "nodes": "max by (node, internal_ip, provider_id) (kube_node_info)",
    "pods": "max by (namespace, pod, node, created_by_kind, created_by_name) (kube_pod_info)",
    "ready": 'max by (namespace, pod) (kube_pod_status_ready{condition="true"})',
    "ended": "max by (namespace, pod, phase) "
    '(kube_pod_status_phase{phase=~"Succeeded|Failed"} == 1)',
    "owners": "max by (namespace, replicaset, owner_kind, owner_name) (kube_replicaset_owner)",
    "apiserver": 'max by (instance) (up{job="apiserver"})',
    "api_codes": 'sum by (class) (label_replace(rate(apiserver_request_total[5m]), "class", "$1", '
    '"code", "(.).*"))',
    "routes": "sum by (envoy_cluster_name, envoy_response_code_class) "
    '(rate(envoy_cluster_upstream_rq_xx{envoy_cluster_name=~"httproute/.+"}[5m]))',
    # A route's rules are separate clusters: their buckets are summed per route first.
    "latency": "histogram_quantile(0.95, sum by (route, le) (label_replace("
    'rate(envoy_cluster_upstream_rq_time_bucket{envoy_cluster_name=~"httproute/.+"}[5m]), '
    '"route", "$1", "envoy_cluster_name", "httproute/([^/]+/[^/]+)/.*")))',
    "budgets": status.BUDGET_QUERY,
    "mem_allocatable": 'max by (node) (kube_node_status_allocatable{resource="memory"})',
    "mem_requested": 'sum by (node) (kube_pod_container_resource_requests{resource="memory"} '
    "* on (namespace, pod) group_left () "
    'max by (namespace, pod) (kube_pod_status_phase{phase="Running"} == 1))',
    # node-exporter's series name its pod, not its node: kube_pod_info says where it runs.
    "mem_used": "sum by (node) ((node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes) "
    "* on (namespace, pod) group_left (node) max by (namespace, pod, node) (kube_pod_info))",
    "slo_rules": 'count by (rule_group) (prometheus_rule_group_rules{rule_group=~".+;slo-.+"})',
    "hostnames": "max by (route_namespace, route, hostname) (gateway_httproute_hostname_info)",
    "backends": "max by (route_namespace, route, backend_service) (gateway_httproute_backend_info)",
    # An EndpointSlice's own `service` label is the scrape's: its Service is a label of it.
    "endpoints": "max by (namespace, label_kubernetes_io_service_name, targetref_name) ("
    'kube_endpointslice_endpoints{ready="true", targetref_kind="Pod"} '
    "* on (namespace, endpointslice) group_left (label_kubernetes_io_service_name) "
    "kube_endpointslice_labels)",
    # Each proxy sees the same members: the most any one sees, summed over a route's rules.
    "healthy": "sum by (route) (label_replace(max by (envoy_cluster_name) ("
    'envoy_cluster_membership_healthy{envoy_cluster_name=~"httproute/.+"}), '
    '"route", "$1", "envoy_cluster_name", "httproute/([^/]+/[^/]+)/.*"))',
}
MEM_WARN, MEM_DOWN = 0.85, 0.95  # a node with more of its allocatable memory used is warn, down
BUDGET_WARN = 0.25  # a route whose namespace has less of an SLO's budget left is warn

transport: httpx.AsyncBaseTransport | None = None  # the tests' stand-in for the network
_cache: tuple[float, dict[str, Any]] | None = None

Series = list[dict[str, Any]]


def _rate(per_second: float) -> str:
    return f"{per_second:.2f} req/s" if per_second < 10 else f"{per_second:.0f} req/s"


def _share(part: float, whole: float) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "0%"


def _traffic(codes: dict[str, float]) -> dict[str, Any]:
    """Requests per second by status class ("2", "5"): the total, and the 4xx and 5xx share."""
    total = sum(codes.values())
    errors = codes.get("5", 0.0)
    return {
        "rate": _rate(total),
        "client_errors": _share(codes.get("4", 0.0), total),
        "errors": _share(errors, total),
        "tone": "warn" if errors > 0 else "ok",
    }


def _entry(balancers: Series | None, nodes: Series | None) -> dict[str, Any] | None:
    if balancers is None:
        return None
    found = []
    for s in balancers:
        m = s["metric"]
        address = m.get("ip") or m.get("hostname")
        found.append(
            {
                "name": f"{m['namespace']}/{m['service']}",
                "front_door": (m["namespace"], m["service"]) == FRONT_DOOR,
                "address": address,
                "tone": "ok" if address else "down",
            }
        )
    found.sort(key=lambda b: (not b["front_door"], b["name"]))
    # kube-state-metrics reports a LoadBalancer Service with no address with no series at all.
    if not any(b["front_door"] for b in found):
        found.insert(0, {"name": "/".join(FRONT_DOOR), "front_door": True, "address": None})
        found[0]["tone"] = "down"
    kind = nodes is not None and any(
        s["metric"].get("provider_id", "").startswith("kind://") for s in nodes
    )
    laptop = [f"localhost:{host} → :{port} ({what})" for host, port, what in LAPTOP_PORTS]
    return {"balancers": found, "laptop": laptop if kind else []}


def _pods(answers: dict[str, Series | None]) -> dict[str, list[dict[str, Any]]] | None:
    """Every pod by node, each with its namespace, workload and state."""
    if answers["pods"] is None:
        return None
    owners = {
        (s["metric"]["namespace"], s["metric"]["replicaset"]): (
            s["metric"]["owner_kind"],
            s["metric"]["owner_name"],
        )
        for s in answers["owners"] or []
        if s["metric"].get("owner_kind") not in (None, "", "<none>")
    }
    ready = {
        (s["metric"]["namespace"], s["metric"]["pod"]): s["value"][1] == "1"
        for s in answers["ready"] or []
    }
    ended = {
        (s["metric"]["namespace"], s["metric"]["pod"]): s["metric"]["phase"]
        for s in answers["ended"] or []
    }
    nodes: dict[str, list[dict[str, Any]]] = {}
    for s in answers["pods"]:
        m = s["metric"]
        key = (m["namespace"], m["pod"])
        kind, name = m.get("created_by_kind", ""), m.get("created_by_name", "")
        kind, name = (
            owners.get((m["namespace"], name), (kind, name))
            if kind == "ReplicaSet"
            else (kind, name)
        )
        if key in ended:
            state = ("completed", "") if ended[key] == "Succeeded" else ("failed", "down")
        elif answers["ready"] is None:
            state = ("unknown", "")
        else:
            state = ("ready", "ok") if ready.get(key) else ("not ready", "warn")
        nodes.setdefault(m.get("node") or "(not scheduled)", []).append(
            {
                "namespace": m["namespace"],
                "name": m["pod"],
                "node": m.get("node") or "(not scheduled)",
                "workload": f"{kind}/{name}" if kind and kind != "<none>" else "no owner",
                "state": state[0],
                "tone": state[1],
            }
        )
    for pods in nodes.values():
        pods.sort(key=lambda p: (p["namespace"], p["workload"], p["name"]))
    return nodes


def _ms(ms: float) -> str:
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms" if ms >= 10 else f"{ms:.1f} ms"


def _lowest_budgets(budgets: Series) -> dict[str, float]:
    """Each namespace's lowest budget left; NaN (too few requests in the window) is none."""
    lowest: dict[str, float] = {}
    for s in budgets:
        left, namespace = float(s["value"][1]), s["metric"].get("namespace")
        if namespace and math.isfinite(left):
            lowest[namespace] = min(left, lowest.get(namespace, left))
    return lowest


def _route_objects(answers: dict[str, Series | None]) -> dict[tuple[str, str], dict[str, Any]]:
    """Each HTTPRoute's hostnames and backend Services (None: the query failed)."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for query, label in (("hostnames", "hostname"), ("backends", "backend_service")):
        for s in answers[query] or []:
            m = s["metric"]
            route = found.setdefault((m["route_namespace"], m["route"]), {})
            route.setdefault(query, []).append(m[label])
    for route in found.values():
        for query in ("hostnames", "backends"):
            route[query] = None if answers[query] is None else sorted(route.get(query, []))
    return found


def _backend_pods(
    answers: dict[str, Series | None], pods: dict[str, list[dict[str, Any]]] | None
) -> dict[tuple[str, str], list[dict[str, Any]]] | None:
    """Each Service's ready pods, as the Nodes list shows them."""
    if answers["endpoints"] is None:
        return None
    known = {(p["namespace"], p["name"]): p for here in (pods or {}).values() for p in here}
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in answers["endpoints"]:
        m = s["metric"]
        key = (m["namespace"], m["targetref_name"])
        pod = known.get(key, {"namespace": key[0], "name": key[1], "node": "", "tone": "ok"})
        service = m.get("label_kubernetes_io_service_name", "")
        found.setdefault((m["namespace"], service), []).append(pod)
    return found


def _routes(answers: dict[str, Series | None]) -> list[dict[str, Any]] | None:
    """Each route's traffic, p95 (None: no request to measure; "unknown": the query failed)
    and its namespace's lowest budget left (None: no SLO, or the query failed); its
    hostnames and backend Services (None: unknown), and Envoy's healthy endpoints for it
    (None: unknown; a route Envoy has no cluster for has none)."""
    if answers["routes"] is None:
        return None
    objects = _route_objects(answers)
    healthy = {s["metric"]["route"]: float(s["value"][1]) for s in answers["healthy"] or []}
    # Every HTTPRoute, at 0 req/s until Envoy has served it.
    codes: dict[tuple[str, str], dict[str, float]] = {key: {} for key in objects}
    for s in answers["routes"]:
        _, namespace, name, *_ = s["metric"]["envoy_cluster_name"].split("/")
        by_class = codes.setdefault((namespace, name), {})
        klass = s["metric"].get("envoy_response_code_class", "")
        by_class[klass] = by_class.get(klass, 0.0) + float(s["value"][1])
    p95 = {
        s["metric"]["route"]: _ms(float(s["value"][1]))
        for s in answers["latency"] or []
        if math.isfinite(float(s["value"][1]))
    }
    budgets = _lowest_budgets(answers["budgets"] or [])
    rule_files = [s["metric"].get("rule_group", "") for s in answers["slo_rules"] or []]
    found = []
    for (ns, name), c in sorted(codes.items()):
        traffic = _traffic(c)
        left = budgets.get(ns)
        unknown: list[str] | None = None if answers["backends"] is None else []
        route = objects.get((ns, name), {"hostnames": [], "backends": unknown})
        members = None if answers["healthy"] is None else healthy.get(f"{ns}/{name}", 0.0)
        budget_tone = (
            "ok" if left is None or left >= BUDGET_WARN else "warn" if left >= 0 else "down"
        )
        found.append(
            {
                "namespace": ns,
                "name": name,
                **traffic,
                "p95": "unknown" if answers["latency"] is None else p95.get(f"{ns}/{name}"),
                "budget": None if left is None else f"{100 * left:.0f}%",
                **route,
                "healthy": None if members is None else int(members),
                "tone": _worse(traffic["tone"], budget_tone, "down" if members == 0 else "ok"),
                "dashboard": _dashboard(
                    ns, name, any(f"/{ns}-{name}-slo-" in f for f in rule_files)
                ),
            }
        )
    return found


def _dashboard(namespace: str, route: str, slo: bool) -> str:
    """The route's SLO dashboard; the front door's, per route, where there is none."""
    uid = f"{route}-slo" if slo else "front-door"
    return f"{pages.GRAFANA}/d/{uid}?{urlencode({'var-namespace': namespace})}"


def _apiserver(up: Series | None, api_codes: Series | None) -> dict[str, Any] | None:
    if up is None:
        return None
    found = [
        {
            "address": s["metric"].get("instance", "?"),
            "up": s["value"][1] == "1",
            "tone": "ok" if s["value"][1] == "1" else "down",
        }
        for s in up
    ]
    traffic = None
    if api_codes is not None:
        traffic = _traffic({s["metric"].get("class", ""): float(s["value"][1]) for s in api_codes})
    return {"instances": found, "traffic": traffic}


def _gib(size: float) -> str:
    return f"{size / 2**30:.1f} GiB"


def _memory(answers: dict[str, Series | None], node: str) -> dict[str, Any]:
    """A node's memory in GiB (None: its query failed, or has no series for the node), the
    share of allocatable used and requested, and the room left: allocatable less the larger of
    the two. Used above MEM_WARN, or requests above allocatable, is warn; above MEM_DOWN is
    down; with allocatable or usage unknown there is no tone."""
    got: dict[str, float | None] = {}
    for what in ("allocatable", "requested", "used"):
        found = {
            s["metric"].get("node"): float(s["value"][1]) for s in answers[f"mem_{what}"] or []
        }
        got[what] = found.get(node)
    alloc, requested, used = got["allocatable"], got["requested"], got["used"]
    share = {
        what: None if size is None or not alloc else size / alloc
        for what, size in (("used", used), ("requested", requested))
    }
    tone, why = "", ""
    if share["used"] is not None:
        tone, why = "ok", ""
        for limit, worse in ((MEM_DOWN, "down"), (MEM_WARN, "warn")):
            if share["used"] > limit:
                tone, why = worse, f"over {limit:.0%} used"
                break
    if share["requested"] is not None and share["requested"] > 1:
        tone, why = _worse(tone, "warn"), why or "overcommitted: requests above allocatable"
    left = None
    if alloc is not None and requested is not None and used is not None:
        left = _gib(max(alloc - max(requested, used), 0))
    return {
        **{what: None if size is None else _gib(size) for what, size in got.items()},
        **{f"{w}_pct": None if s is None else round(100 * s) for w, s in share.items()},
        **{f"{w}_bar": None if s is None else min(100, round(100 * s)) for w, s in share.items()},
        "left": left,
        "tone": tone,
        "why": why,
    }


def shape(answers: dict[str, Series | None]) -> dict[str, Any]:
    """The tab's view from each query's series (None: the query failed)."""
    pods = _pods(answers)
    nodes = None
    if answers["nodes"] is not None:
        names = {s["metric"]["node"]: s["metric"].get("internal_ip", "") for s in answers["nodes"]}
        nodes = []
        for name in sorted(set(names) | set(pods or {})):
            here = None if pods is None else pods.get(name, [])
            groups: dict[str, list[dict[str, Any]]] = {}
            for pod in here or []:
                groups.setdefault(pod["namespace"], []).append(pod)
            nodes.append(
                {
                    "name": name,
                    "ip": names.get(name, ""),
                    "pods": None if here is None else len(here),
                    "memory": _memory(answers, name),
                    "namespaces": [
                        {
                            "name": ns,
                            "id": f"graph-{name}-{ns}",
                            "pods": p,
                            "tone": _worst(p),
                            "logs": pages.logs_url([ns]),
                        }
                        for ns, p in sorted(groups.items())
                    ],
                }
            )
    routes = _routes(answers)
    behind = _backend_pods(answers, pods)
    path = None
    if routes is not None:
        # A box per route: its backend Services and their ready pods.
        path = [
            {
                "namespace": r["namespace"],
                "services": r["backends"],
                "routes": [r],
                "pods": None
                if behind is None or r["backends"] is None
                else sorted(
                    (p for svc in r["backends"] for p in behind.get((r["namespace"], svc), [])),
                    key=lambda p: p["name"],
                ),
            }
            for r in routes
        ]
    return {
        "entry": _entry(answers["balancers"], answers["nodes"]),
        "apiserver": _apiserver(answers["apiserver"], answers["api_codes"]),
        "path": path,
        "drawing": None if path is None else draw(path),
        "nodes": nodes,
        "multi_node": nodes is not None and len(nodes) > 1,
    }


def _worse(*tones: str) -> str:
    return next((t for t in ("down", "warn") if t in tones), "ok")


def _worst(pods: list[dict[str, Any]]) -> str:
    tones = {p["tone"] for p in pods}
    return next((t for t in ("down", "warn") if t in tones), "ok")


# The request path's drawing: three columns in a 900-wide viewBox.
DOOR_X, ROUTE_X, NS_X, WIDTH = 10, 230, 520, 900
ROUTE_H, POD_H, HEAD_H, GAP = 38, 15, 22, 14


def draw(path: list[dict[str, Any]]) -> dict[str, Any]:
    """Each namespace's box and its routes' boxes, top to bottom, the front door centred
    on them, and an edge from the door to each route and from each route to its box."""
    y, boxes = 0, []
    for ns in path:
        pods = ns["pods"] or []
        height = max(len(ns["routes"]) * (ROUTE_H + 6) - 6, HEAD_H + max(len(pods), 1) * POD_H + 6)
        routes = [
            {**r, "y": y + i * (ROUTE_H + 6), "mid": y + i * (ROUTE_H + 6) + ROUTE_H // 2}
            for i, r in enumerate(ns["routes"])
        ]
        boxes.append(
            {
                "namespace": ns["namespace"],
                "logs": pages.logs_url([ns["namespace"]]),
                "services": ns["services"],
                "y": y,
                "height": height,
                "routes": routes,
                "pods": [{**p, "y": y + HEAD_H + i * POD_H + 11} for i, p in enumerate(pods)],
                "unknown": ns["pods"] is None,
                "tone": _worst(pods) if pods else "",
            }
        )
        y += height + GAP
    height = max(y - GAP, ROUTE_H)
    return {
        "width": WIDTH,
        "height": height,
        "door": {"x": DOOR_X, "y": height // 2 - 24, "mid": height // 2},
        "boxes": boxes,
        "x": {"route": ROUTE_X, "ns": NS_X},
    }


async def _query(client: httpx.AsyncClient, query: str) -> Series:
    response = await client.get("/api/v1/query", params={"query": query})
    result: Series = response.raise_for_status().json()["data"]["result"]
    return result


async def read() -> dict[str, Any]:
    """The view and each failed query's `errors`. Cached for monitors.TTL when every query
    answers."""
    return await refresh.cached("graph", _cache, monitors.TTL, _read)


async def _read() -> dict[str, Any]:
    global _cache
    with upstream.timed("graph"):
        async with httpx.AsyncClient(
            base_url=monitors.PROMETHEUS_URL, verify=upstream.TLS, transport=transport
        ) as client:
            found = await asyncio.gather(
                *(_query(client, q) for q in QUERIES.values()), return_exceptions=True
            )
    answers: dict[str, Series | None] = {}
    errors = []
    for name, answer in zip(QUERIES, found, strict=True):
        if isinstance(answer, httpx.HTTPError):
            errors.append(f"{name}: {str(answer) or type(answer).__name__}")
            answers[name] = None
        elif isinstance(answer, BaseException):
            raise answer
        else:
            answers[name] = answer
    view = {**shape(answers), "errors": errors}
    _cache = None if errors else (time.monotonic(), view)  # a failure is read again
    return view
