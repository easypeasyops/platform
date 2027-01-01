"""The kind front door (deploy/kind/gateway/gateway.yaml, deploy/kind/tools/, scripts/cluster.sh).

The users' listener and the dev tools' listener must stay apart, and the laptop ports in
scripts/cluster.sh must forward to the listeners' ports on the Gateway's load balancer.
Its metrics (the platform chart's templates/monitoring.yaml): Prometheus must find the
proxies and the controller where Envoy Gateway runs them.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_platform import REPO, _from_platform_yaml, _root

ROOT = Path(__file__).resolve().parent.parent
# The app's listener admits every app's namespaces, by the label the apps ApplicationSet
# gives them (platform plan 5.7); the tools' listener, namespaces by name: the tools' own
# (deploy/kind/tools/) and those of the apps that are tools (their routes name the listener,
# the service chart's gateway.sectionName).
APP_NAMESPACES = {"key": "easypeasyops.github.io/app", "operator": "Exists"}
TOOL_NAMESPACES = {"argocd", "monitoring", "headlamp"}
TOOL_APP_NAMESPACES = {"servicemonitor-ops"}
LISTENER_NAMESPACES = {"http": APP_NAMESPACES, "tools": TOOL_NAMESPACES | TOOL_APP_NAMESPACES}
CHART = ROOT / "deploy/argocd/platform"
APP_PROBES = ROOT / "apps/front-door-probes.yaml"  # the root's second values file

_spec = importlib.util.spec_from_file_location("check_apps", ROOT / "scripts/check-apps.py")
assert _spec
assert _spec.loader
check_apps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_apps)


def _docs(path: Path) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def _gateway_docs() -> dict[str, dict[str, Any]]:
    return {d["kind"]: d for d in _docs(ROOT / "deploy/kind/gateway/gateway.yaml")}


def test_each_listener_admits_only_its_namespaces() -> None:
    listeners = _gateway_docs()["Gateway"]["spec"]["listeners"]
    assert {listener["name"] for listener in listeners} == set(LISTENER_NAMESPACES)
    for listener in listeners:
        (expr,) = listener["allowedRoutes"]["namespaces"]["selector"]["matchExpressions"]
        if listener["name"] == "http":
            assert expr == APP_NAMESPACES
        else:
            assert expr["key"] == "kubernetes.io/metadata.name"
            assert expr["operator"] == "In"
            assert set(expr["values"]) == LISTENER_NAMESPACES["tools"]


def test_tool_routes_attach_to_the_tools_listener_only() -> None:
    routes = [d for f in sorted((ROOT / "deploy/kind/tools").glob("*.yaml")) for d in _docs(f)]
    assert {r["metadata"]["name"] for r in routes} == {
        "argocd",
        "grafana",
        "prometheus",
        "alertmanager",
        "headlamp",
    }
    for route in routes:
        assert route["metadata"]["namespace"] in TOOL_NAMESPACES
        assert route["spec"]["parentRefs"] == [
            {"name": "front-door", "namespace": "gateway", "sectionName": "tools"}
        ]
        assert route["spec"]["hostnames"] == [f"{route['metadata']['name']}.localhost"]


def _wave(doc: dict[str, Any]) -> int:
    annotations = doc["metadata"].get("annotations") or {}
    return int(annotations.get("argocd.argoproj.io/sync-wave", "0"))


def test_the_envoy_proxy_exists_before_its_gateway_class() -> None:
    """A GatewayClass created before the EnvoyProxy it names is marked InvalidParameters,
    and Envoy Gateway doesn't always re-check it: the gateway Application stays Degraded."""
    docs = _gateway_docs()
    ref = docs["GatewayClass"]["spec"]["parametersRef"]
    proxy = docs["EnvoyProxy"]["metadata"]
    assert (ref["name"], ref["namespace"]) == (proxy["name"], proxy["namespace"])
    assert _wave(docs["EnvoyProxy"]) < _wave(docs["GatewayClass"])


def test_service_chart_defaults_name_this_gateway() -> None:
    """An app that leaves the chart's defaults attaches to this Gateway, and its canary
    traffic goes to this Gateway's proxies."""
    docs = _gateway_docs()
    chart = yaml.safe_load((ROOT / "charts/service/values.yaml").read_text())
    gateway = docs["Gateway"]["metadata"]
    assert (chart["gateway"]["name"], chart["gateway"]["namespace"]) == (
        gateway["name"],
        gateway["namespace"],
    )
    proxy = docs["EnvoyProxy"]
    service = proxy["spec"]["provider"]["kubernetes"]["envoyService"]["name"]
    url = chart["canary"]["analysis"]["syntheticTraffic"]["url"]
    assert url == f"http://{service}.{proxy['metadata']['namespace']}.svc"


def test_front_door_ports_forward_to_the_load_balancer() -> None:
    """The proxies' Service is a LoadBalancer, as on a cloud (PT-117), and the laptop's
    forwarders go to its load balancer on the listeners' ports, by the Service's name."""
    docs = _gateway_docs()
    listeners = {
        listener["port"]: listener["name"] for listener in docs["Gateway"]["spec"]["listeners"]
    }
    proxy = docs["EnvoyProxy"]
    service = proxy["spec"]["provider"]["kubernetes"]["envoyService"]
    assert service["type"] == "LoadBalancer"
    assert service["externalTrafficPolicy"] == "Cluster"

    script = (ROOT / "scripts/cluster.sh").read_text()
    match = re.search(r"^FRONT_DOOR_SERVICE=(\S+)", script, re.M)
    assert match, "scripts/cluster.sh has no FRONT_DOOR_SERVICE"
    assert match[1] == f"{proxy['metadata']['namespace']}/{service['name']}"
    match = re.search(r"^FRONT_DOOR_PORTS=\(([^)]*)\)", script, re.M)
    assert match, "scripts/cluster.sh has no FRONT_DOOR_PORTS"
    forwarded = {int(host): int(port) for host, port in re.findall(r'"(\d+):(\d+)"', match[1])}
    # The docs and the Argo CD / Grafana settings use 8080 for users, 8090 for the tools.
    by_listener = {listeners[port]: host for host, port in forwarded.items()}
    assert by_listener == {"http": 8080, "tools": 8090}


def _platform(*sets: str) -> list[dict[str, Any]]:
    """What the platform chart renders: the child Applications and the root's own resources."""
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    args = [arg for s in ("arch=amd64", *sets) for arg in ("--set", s)]
    out = subprocess.run(
        [
            "helm",
            "template",
            "platform",
            str(CHART),
            "-f",
            str(APP_PROBES),
            *_from_platform_yaml(),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _monitors(*sets: str) -> dict[str, dict[str, Any]]:
    return {
        d["kind"]: d
        for d in _platform(*sets)
        if d["kind"] in {"PodMonitor", "ServiceMonitor"} and "envoy" in d["metadata"]["name"]
    }


def test_the_front_door_is_scraped_where_envoy_gateway_runs() -> None:
    """The monitors live in the root's namespace, which always exists, and select across to
    the namespace the envoy-gateway Application deploys into; without monitoring (no
    Prometheus Operator CRDs) they aren't rendered."""
    apps = {d["metadata"]["name"]: d for d in _platform() if d["kind"] == "Application"}
    runs_in = apps["envoy-gateway"]["spec"]["destination"]["namespace"]
    root = _root()
    monitors = _monitors()
    assert set(monitors) == {"PodMonitor", "ServiceMonitor"}
    for monitor in monitors.values():
        assert monitor["metadata"]["namespace"] == root["spec"]["destination"]["namespace"]
        assert monitor["spec"]["namespaceSelector"] == {"matchNames": [runs_in]}
    # The proxy: Envoy's own Prometheus endpoint (EnvoyProxy's default, not switched off).
    (endpoint,) = monitors["PodMonitor"]["spec"]["podMetricsEndpoints"]
    assert (endpoint["port"], endpoint["path"]) == ("metrics", "/stats/prometheus")
    telemetry = _gateway_docs()["EnvoyProxy"]["spec"].get("telemetry", {})
    assert "metrics" not in telemetry, "check metrics.prometheus is still on, then update this"
    assert not _monitors("components.monitoring=false")


# The access log's fields (RUNBOOK, The access log): what the queries search by, and
# nothing that can hold a secret. A header beyond these, or a path with its query, fails.
ACCESS_LOG_FIELDS = {"time", "msg", "request_id", "authority", "path", "response_code"}
ACCESS_LOG_HEADERS = {":METHOD", ":AUTHORITY", "X-REQUEST-ID"}


def test_the_proxy_logs_each_request_as_json_without_secrets() -> None:
    (setting,) = _gateway_docs()["EnvoyProxy"]["spec"]["telemetry"]["accessLog"]["settings"]
    # No type: route-level lines plus listener-level ones for requests no route matched.
    assert "type" not in setting
    assert "matches" not in setting
    assert setting["format"]["type"] == "JSON"
    assert setting["sinks"] == [{"type": "File", "file": {"path": "/dev/stdout"}}]
    fields = setting["format"]["json"]
    assert set(fields) >= ACCESS_LOG_FIELDS
    assert fields["request_id"] == "%REQ(X-REQUEST-ID)%"
    for value in fields.values():
        headers = set(re.findall(r"%REQ\(([^)?]+)\)%", value))
        assert headers <= ACCESS_LOG_HEADERS, f"{value}: logs a header that may hold a secret"
        assert not re.search(r"%(REQ|RESP|TRAILER)\([^)]*PATH", value), f"{value}: query string"


def test_a_routes_series_say_which_route() -> None:
    """Envoy's name for a route's backends becomes route_namespace and route; its own
    clusters (xds_cluster, prometheus_stats) get neither. Prometheus anchors the regex."""
    (endpoint,) = _monitors()["PodMonitor"]["spec"]["podMetricsEndpoints"]
    relabelings = {r["targetLabel"]: r for r in endpoint["metricRelabelings"]}
    assert set(relabelings) == {"route_namespace", "route"}
    for label, want in (("route_namespace", "aipostit-prod"), ("route", "aipostit")):
        rule = relabelings[label]
        assert rule["sourceLabels"] == ["envoy_cluster_name"]
        match = re.fullmatch(rule["regex"], "httproute/aipostit-prod/aipostit/rule/0")
        assert match
        assert match.expand(rule["replacement"].replace("$", "\\")) == want
        assert not re.fullmatch(rule["regex"], "xds_cluster")


@pytest.mark.integration
def test_the_controllers_service_has_the_port_the_monitor_scrapes() -> None:
    """The ServiceMonitor names a label and a port of the Service Envoy Gateway's chart
    renders: a chart bump that renames either must fail here, not as a missing target.
    (The proxy's pods are made by the controller, not rendered: the cluster shows those.)"""
    monitor = _monitors()["ServiceMonitor"]["spec"]
    values = yaml.safe_load((CHART / "values.yaml").read_text())["charts"]["envoyGateway"]
    out = subprocess.run(
        [
            *("helm", "template", "eg", f"{values['repo']}@{values['digest']}"),
            *("--namespace", "envoy-gateway-system"),
            *("--values", str(ROOT / "deploy/kind/envoy-gateway-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    selected = [
        d
        for d in yaml.safe_load_all(out)
        if d
        and d["kind"] == "Service"
        and monitor["selector"]["matchLabels"].items() <= d["metadata"]["labels"].items()
    ]
    (service,) = selected
    (endpoint,) = monitor["endpoints"]
    assert endpoint["port"] in {port["name"] for port in service["spec"]["ports"]}


def _as_shipped(name: str) -> str:
    """A file from files/ as the chart ships it: its runbook links absolute on the repoURL
    cluster.sh gives the chart (templates/_helpers.tpl, platform.file, which rewrites only the
    `: ` and `"` forms the files use; PT-275)."""
    repo = REPO.removesuffix(".git")  # platform.yaml's, as cluster.sh passes it (PT-281)
    text = (CHART / f"files/{name}").read_text()
    return text.replace("docs/RUNBOOK.md#", f"{repo}/blob/main/docs/RUNBOOK.md#")


def test_the_dashboard_ships_with_monitoring_and_the_runbook_links_it() -> None:
    def dashboards(*sets: str) -> list[dict[str, Any]]:
        return [
            d
            for d in _platform(*sets)
            if d["kind"] == "ConfigMap" and d["metadata"]["labels"].get("grafana_dashboard") == "1"
        ]

    shipped = {c["metadata"]["name"]: c for c in dashboards()}
    assert set(shipped) == {
        "front-door-dashboard",
        "request-trace-dashboard",
        "logs-dashboard",
        "slo-alert-dashboard",
    }
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    for name, config_map in shipped.items():
        (text,) = config_map["data"].values()
        dashboard = json.loads(text)  # the chart hands Grafana the file, links made absolute
        assert dashboard == json.loads(_as_shipped(f"{name}.json"))
        link = f"{values['grafana']['grafana.ini']['server']['root_url']}/d/{dashboard['uid']}"
        assert link in (ROOT / "docs/RUNBOOK.md").read_text()
    assert not dashboards("components.monitoring=false")


def test_the_request_trace_dashboard_reads_what_the_access_log_writes() -> None:
    """Its first panel searches the proxies' stream by the fields the access log format
    writes, and a click on a request_id opens the dashboard on that request; the others find
    the request's lines in every namespace: by field, never by a stream label."""
    dashboard = json.loads((CHART / "files/request-trace-dashboard.json").read_text())
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    (source,) = (
        s
        for s in values["grafana"]["datasources"]["datasources.yaml"]["datasources"]
        if s["name"] == "VictoriaLogs"
    )
    door, *lines = dashboard["panels"]
    for panel in dashboard["panels"]:
        assert panel["datasource"] == {"type": source["type"], "uid": source["uid"]}
    (setting,) = _gateway_docs()["EnvoyProxy"]["spec"]["telemetry"]["accessLog"]["settings"]
    (target,) = door["targets"]
    stream = '{kubernetes.pod_namespace="envoy-gateway-system", kubernetes.container_name="envoy"}'
    assert target["expr"].startswith(stream + ' authority:~"$host" path:~"$path" | fields ')
    listed = target["expr"].split("| fields ")[1].split(" |")[0]
    fields = set(listed.replace(",", " ").split())
    assert "request_id" in fields
    assert fields - {"_time"} <= set(setting["format"]["json"])
    (override,) = door["fieldConfig"]["overrides"]
    assert override["matcher"] == {"id": "byName", "options": "request_id"}
    (link,) = override["properties"][0]["value"]
    assert link["url"].startswith(f"/d/{dashboard['uid']}?var-request_id=${{__value.raw}}&")
    assert {v["name"] for v in dashboard["templating"]["list"]} == {"host", "path", "request_id"}
    for panel in lines:
        (target,) = panel["targets"]
        # `request_id:*`: an emptied box must not match every line that has no request_id.
        assert target["expr"].startswith('request_id:="$request_id" request_id:*'), panel["title"]
        assert "{" not in target["expr"], panel["title"]


def test_the_logs_dashboard_reads_one_namespace_from_the_log_store() -> None:
    """Every panel reads VictoriaLogs and only the namespaces picked, by the stream label the
    collector writes; the errors are the same lines in the table and in full (PT-392)."""
    dashboard = json.loads((CHART / "files/logs-dashboard.json").read_text())
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    (source,) = (
        s
        for s in values["grafana"]["datasources"]["datasources.yaml"]["datasources"]
        if s["name"] == "VictoriaLogs"
    )
    assert dashboard["uid"] == "logs"
    (variable,) = dashboard["templating"]["list"]
    assert (variable["name"], variable["current"]["value"]) == ("namespace", ".*")
    levels, grouped, lines = dashboard["panels"]
    stream = '{kubernetes.pod_namespace=~"$namespace"}'
    errors = stream + ' level:~"(?i)^(error|err|critical|fatal)$"'
    for panel in dashboard["panels"]:
        assert panel["datasource"] == {"type": source["type"], "uid": source["uid"]}
        (target,) = panel["targets"]
        assert target["datasource"] == panel["datasource"]
        assert target["expr"].startswith(stream + " "), panel["title"]
    assert levels["targets"][0]["expr"] == stream + " | stats by (level) count() lines"
    assert levels["targets"][0]["queryType"] == "statsRange"
    by = "kubernetes.pod_namespace, kubernetes.container_name, _msg"
    assert grouped["targets"][0]["expr"].startswith(f"{errors} | stats by ({by}) count() lines |")
    assert lines["targets"][0]["expr"] == errors


def test_the_dashboard_reads_the_series_the_monitors_make() -> None:
    """Every query selects the proxies' or the controller's job, or kube-state-metrics' for
    the routes' status, and breaks a route's series down by the labels the PodMonitor adds:
    a renamed label must fail here, not as an empty panel. The three things the ticket asks
    for are there, per route, and the routes with no backend."""
    monitors = _monitors()
    # The proxies' job: the one the PodMonitor's jobLabel gives them.
    proxies = monitors["PodMonitor"]["spec"]
    assert proxies["selector"]["matchLabels"][proxies["jobLabel"]] == "envoy"
    (endpoint,) = monitors["PodMonitor"]["spec"]["podMetricsEndpoints"]
    route_labels = {r["targetLabel"] for r in endpoint["metricRelabelings"]}
    dashboard = json.loads((CHART / "files/front-door-dashboard.json").read_text())
    queries = {
        panel["title"]: target["expr"]
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
    }
    for title, expr in queries.items():
        assert re.search(r'job="(envoy(-gateway)?|kube-state-metrics|front-door)"', expr), title
        for label in re.findall(r"\broute\w*", expr):
            assert label in route_labels, f"{title}: {label}"
    for title, metric in (
        ("Request rate", "envoy_cluster_upstream_rq_total"),
        ("Error rate (5xx share)", 'envoy_cluster_upstream_rq_xx{job="envoy",route_namespace'),
        ("Latency, p95", "envoy_cluster_upstream_rq_time_bucket"),
        ("Routes with no backend", _route_status_series() + '{job="kube-state-metrics"'),
    ):
        assert metric in queries[title], title
        assert "by (route_namespace, route" in queries[title], title
    # The probes (_probes): what each one answered, by the labels the Probes give them.
    for title in ("Probes failing now", "Probe result"):
        assert 'probe_success{job="front-door"}' in queries[title], title
        assert "by (hostname, listener)" in queries[title], title


def _route_status_series() -> str:
    """The series kube-state-metrics makes of every HTTPRoute's conditions (custom resource
    state, deploy/kind/monitoring-values.yaml): it may read the routes, and labels each
    series as the PodMonitor labels a route's Envoy series, plus the condition's own."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    ksm = values["kube-state-metrics"]
    assert ksm["customResourceState"]["enabled"] is True
    (resource,) = [
        r
        for r in ksm["customResourceState"]["config"]["spec"]["resources"]
        if r["groupVersionKind"]["kind"] == "HTTPRoute"
    ]
    assert {
        "apiGroups": [resource["groupVersionKind"]["group"]],
        "resources": ["httproutes", "gateways"],
        "verbs": ["list", "watch"],
    } in ksm["rbac"]["extraRules"]
    assert resource["labelsFromPath"] == {
        "route_namespace": ["metadata", "namespace"],
        "route": ["metadata", "name"],
    }
    (metric,) = [m for m in resource["metrics"] if m["name"] == "status_condition"]
    gauge = metric["each"]["gauge"]
    assert gauge["labelsFromPath"] == {"type": ["type"], "reason": ["reason"]}
    assert gauge["valueFrom"] == ["status"]  # "True" is 1, "False" 0
    return f"{resource['metricNamePrefix']}_{metric['name']}"


def _route_path_series() -> dict[str, str]:
    """The series kube-state-metrics makes of where each HTTPRoute leads (servicemonitor's
    Graph, PT-129): one per hostname, and one per backend Service of the first rule, with
    the route's labels."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    (resource,) = [
        r
        for r in values["kube-state-metrics"]["customResourceState"]["config"]["spec"]["resources"]
        if r["groupVersionKind"]["kind"] == "HTTPRoute"
    ]
    infos = {
        m["name"]: m["each"]["info"] for m in resource["metrics"] if m["each"]["type"] == "Info"
    }
    assert infos["hostname_info"] == {
        "path": ["spec", "hostnames"],
        "labelsFromPath": {"hostname": []},
    }
    assert infos["backend_info"] == {
        "path": ["spec", "rules", "0", "backendRefs"],
        "labelsFromPath": {"backend_service": ["name"]},
    }
    return {name: f"{resource['metricNamePrefix']}_{name}" for name in infos}


def _gateway_series() -> dict[str, str]:
    """The series kube-state-metrics makes of the Gateways' conditions and their listeners'
    Accepted condition, labelled with the Gateway's namespace and name."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    (resource,) = [
        r
        for r in values["kube-state-metrics"]["customResourceState"]["config"]["spec"]["resources"]
        if r["groupVersionKind"]["kind"] == "Gateway"
    ]
    assert resource["labelsFromPath"] == {
        "gateway_namespace": ["metadata", "namespace"],
        "gateway": ["metadata", "name"],
    }
    metrics = {m["name"]: m["each"]["gauge"] for m in resource["metrics"]}
    assert metrics["status_condition"]["labelsFromPath"] == {"type": ["type"], "reason": ["reason"]}
    listener = metrics["listener_accepted"]
    assert listener["labelsFromPath"]["listener"] == ["name"]
    assert listener["valueFrom"] == ["conditions", "[type=Accepted]", "status"]
    return {name: f"{resource['metricNamePrefix']}_{name}" for name in metrics}


@pytest.mark.integration
def test_the_stack_hands_kube_state_metrics_the_route_config() -> None:
    """The values are the kube-state-metrics subchart's: a stack bump that renames one must
    fail here, not as an alert that can never fire. Rendered, kube-state-metrics is started
    with the config and may list and watch HTTPRoutes."""
    series = _route_status_series()
    chart = yaml.safe_load((CHART / "values.yaml").read_text())["charts"]["kubePrometheusStack"]
    out = subprocess.run(
        [
            *("helm", "template", "monitoring", f"{chart['repo']}@{chart['digest']}"),
            *("--namespace", "monitoring"),
            *("--values", str(ROOT / "deploy/kind/monitoring-values.yaml")),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [
        d for d in yaml.safe_load_all(out) if d and "kube-state-metrics" in d["metadata"]["name"]
    ]
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    (flag,) = [a for a in container["args"] if a.startswith("--custom-resource-state-config-file=")]
    # Both entries: the EndpointSlices' Service (PT-129) and every pod's labels (PT-132).
    assert (
        "--metric-labels-allowlist=endpointslices=[kubernetes.io/service-name],pods=[*]"
        in container["args"]
    )
    (config_map,) = [d for d in docs if d["kind"] == "ConfigMap"]
    resources = yaml.safe_load(config_map["data"][Path(flag.split("=")[1]).name])["spec"][
        "resources"
    ]
    names = {f"{r['metricNamePrefix']}_{m['name']}" for r in resources for m in r["metrics"]}
    assert {series, *_gateway_series().values(), *_route_path_series().values()} <= names
    (role,) = [d for d in docs if d["kind"] == "ClusterRole"]
    assert {
        "apiGroups": ["gateway.networking.k8s.io"],
        "resources": ["httproutes", "gateways"],
        "verbs": ["list", "watch"],
    } in role["rules"]


def test_the_front_door_alerts_ship_as_the_rules_file_says() -> None:
    (rule,) = [
        d
        for d in _platform()
        if d["kind"] == "PrometheusRule" and d["metadata"]["name"] == "front-door"
    ]
    assert rule["spec"] == yaml.safe_load(_as_shipped("front-door-rules.yaml"))
    alerts = {a["alert"]: a for group in rule["spec"]["groups"] for a in group["rules"]}
    # The proxies and the controller: absent from the jobs their monitors give them, so a
    # pod that is gone (no target left to be down) counts as down.
    proxies = _monitors()["PodMonitor"]["spec"]
    job = proxies["selector"]["matchLabels"][proxies["jobLabel"]]
    assert alerts.pop("FrontDoorDown")["expr"] == f'absent(up{{job="{job}"}} == 1)'
    controller = alerts.pop("FrontDoorControllerDown")
    assert controller["expr"] == 'absent(up{job="envoy-gateway"} == 1)'
    # The Gateway's: its status, and its listeners', naming the Gateway.
    gateway = _gateway_series()
    for name, series in (
        ("FrontDoorGatewayNotProgrammed", gateway["status_condition"]),
        ("FrontDoorListenerNotAccepted", gateway["listener_accepted"]),
    ):
        alert = alerts.pop(name)
        assert series + '{job="kube-state-metrics"' in alert["expr"]
        assert (
            "{{ $labels.gateway_namespace }}/{{ $labels.gateway }}"
            in (alert["annotations"]["summary"])
        )
    # The rest read the routes' status, and name the route: no backend, with or without
    # traffic.
    assert alerts
    for alert in alerts.values():
        assert _route_status_series() + '{job="kube-state-metrics"' in alert["expr"]
        assert "by (route_namespace, route, type, reason)" in alert["expr"]
        assert (
            "{{ $labels.route_namespace }}/{{ $labels.route }}" in (alert["annotations"]["summary"])
        )


def test_the_probes_go_through_the_proxies_one_module_per_listener() -> None:
    """The blackbox exporter (deploy/kind/blackbox-exporter-values.yaml) sends each probe to
    the proxies' Service as a proxy request, so it takes a listener and a route as a user's
    does: one module per listener, at the Service's port for it, never resolving the name
    itself (a `.localhost` name is the exporter's own pod)."""
    values = yaml.safe_load((ROOT / "deploy/kind/blackbox-exporter-values.yaml").read_text())
    service = _gateway_docs()["EnvoyProxy"]["spec"]["provider"]["kubernetes"]["envoyService"]
    ports = {
        listener["name"]: listener["port"]
        for listener in _gateway_docs()["Gateway"]["spec"]["listeners"]
    }
    modules = values["config"]["modules"]
    assert set(modules) == {f"front_door_{name}" for name in LISTENER_NAMESPACES}
    for listener, port in ports.items():
        http = modules[f"front_door_{listener}"]["http"]
        assert http["proxy_url"] == f"http://{service['name']}.envoy-gateway-system.svc:{port}"
        assert http["skip_resolve_phase_with_proxy"] is True
        assert http["follow_redirects"] is False
    # Only Prometheus's namespace may ask it to fetch a URL.
    assert values["networkPolicy"] == {
        "enabled": True,
        "allowMonitoringNamespace": True,
        "monitoringNamespaceName": "monitoring",
    }
    apps = {d["metadata"]["name"]: d for d in _platform() if d["kind"] == "Application"}
    assert apps["blackbox-exporter"]["spec"]["destination"]["namespace"] == "monitoring"
    assert apps["envoy-gateway"]["spec"]["destination"]["namespace"] == "envoy-gateway-system"
    assert "blackbox-exporter" not in {
        d["metadata"]["name"] for d in _platform("components.monitoring=false")
    }


def _probes() -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d["spec"] for d in _platform() if d["kind"] == "Probe"}


def test_every_hostname_on_the_front_door_is_probed_every_minute() -> None:
    """One Probe per entry of appFrontDoorProbes (the apps') and frontDoorProbes (the
    tools'), through the module for its listener, at the exporter's Service. The tool routes
    are all there, at the listener they attach to; the apps' hostnames, on either listener,
    are checked against their rendered routes by scripts/check-apps.py (as is any other
    entry: one no route serves fails there)."""
    entries = (
        yaml.safe_load(APP_PROBES.read_text())["appFrontDoorProbes"]
        + yaml.safe_load((CHART / "values.yaml").read_text())["frontDoorProbes"]
    )
    probes = _probes()
    assert len(probes) == len(entries)
    exporter = yaml.safe_load((ROOT / "deploy/kind/blackbox-exporter-values.yaml").read_text())
    for entry in entries:
        probe = probes[f"front-door-{entry['hostname'].replace('.', '-')}"]
        assert probe["jobName"] == "front-door"
        assert probe["interval"] == "60s"
        assert probe["module"] == f"front_door_{entry['listener']}"
        assert probe["module"] in exporter["config"]["modules"]
        assert probe["prober"]["url"] == f"{exporter['fullnameOverride']}.monitoring.svc:9115"
        assert probe["targets"]["staticConfig"] == {
            "static": [f"http://{entry['hostname']}{entry['path']}"],
            "labels": {"hostname": entry["hostname"], "listener": entry["listener"]},
        }
    tools = {
        hostname
        for f in sorted((ROOT / "deploy/kind/tools").glob("*.yaml"))
        for route in _docs(f)
        for hostname in route["spec"]["hostnames"]
    }
    assert tools <= {e["hostname"] for e in entries if e["listener"] == "tools"}
    assert not tools & {e["hostname"] for e in entries if e["listener"] != "tools"}
    assert {e["listener"] for e in entries} == set(LISTENER_NAMESPACES)
    assert not [d for d in _platform("components.monitoring=false") if d["kind"] == "Probe"]
    # Prometheus picks up Probes from any release, as it does the monitors.
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    assert values["prometheus"]["prometheusSpec"]["probeSelectorNilUsesHelmValues"] is False


def test_the_probe_alert_ships_as_the_rules_file_says() -> None:
    """It reads the Probes' job and names the hostname, aggregated to the Probes' own labels
    (no namespace: Alertmanager routes it to the platform by its name)."""
    (rule,) = [
        d
        for d in _platform()
        if d["kind"] == "PrometheusRule" and d["metadata"]["name"] == "front-door-probes"
    ]
    rules = yaml.safe_load(_as_shipped("front-door-probes-rules.yaml"))
    assert rule["spec"] == rules
    ((alert,),) = [group["rules"] for group in rules["groups"]]
    assert alert["alert"].startswith("FrontDoor")
    assert 'max by (hostname, listener) (probe_success{job="front-door"})' in alert["expr"]
    assert "{{ $labels.hostname }}" in alert["annotations"]["summary"]
    assert {p["jobName"] for p in _probes().values()} == {"front-door"}


def _check_probes(
    routes: dict[str, str], probes: dict[str, str], tools: dict[str, str] | None = None
) -> list[str]:
    """scripts/check-apps.py's errors for apps serving `routes` (hostname: listener) while
    appFrontDoorProbes is `probes` (the same) and frontDoorProbes is `tools`."""
    check_apps.errors.clear()
    check_apps.hostnames.clear()
    check_apps.hostnames.update({h: (ln, "apps/x/envs/ops.yaml") for h, ln in routes.items()})
    check_apps.check_probes(
        [{"hostname": h, "listener": ln, "path": "/healthz"} for h, ln in probes.items()],
        [{"hostname": h, "listener": ln, "path": "/healthz"} for h, ln in (tools or {}).items()],
    )
    errors = list(check_apps.errors)
    check_apps.errors.clear()
    check_apps.hostnames.clear()
    return errors


def test_an_apps_hostname_is_probed_on_the_listener_its_route_names() -> None:
    """An app on the tools listener (gateway.sectionName) needs a `tools` probe: an `http`
    one would ask the users' listener, which doesn't serve it. A probe no app's route serves
    fails too, unless it is one of the tools' own routes (the test above holds those)."""
    assert _check_probes({"x.localhost": "tools"}, {"x.localhost": "tools"}) == []
    assert _check_probes({"x.localhost": "http"}, {"x.localhost": "http"}) == []
    assert _check_probes({"x.localhost": "tools"}, {}, {"x.localhost": "tools"}) == []
    (error,) = _check_probes({"x.localhost": "tools"}, {"x.localhost": "http"})
    assert error == (
        "apps/front-door-probes.yaml: x.localhost (apps/x/envs/ops.yaml) "
        "is not in appFrontDoorProbes on listener tools"
    )
    (error,) = _check_probes({"x.localhost": "tools"}, {}, {"x.localhost": "http"})
    assert error.startswith("deploy/argocd/platform/values.yaml: x.localhost")
    assert error.endswith("is not in frontDoorProbes on listener tools")
    (error,) = _check_probes({"x.localhost": "tools"}, {})
    assert error.startswith("apps/front-door-probes.yaml: ")
    assert "is not in appFrontDoorProbes" in error
    (error,) = _check_probes({}, {"x.localhost": "tools"})
    assert error == (
        "apps/front-door-probes.yaml: appFrontDoorProbes has x.localhost, "
        "which no app's route serves"
    )
    (error,) = _check_probes({}, {}, {"x.localhost": "tools"})
    assert error.startswith("deploy/argocd/platform/values.yaml: frontDoorProbes has x.localhost")
    assert _check_probes({}, {}, {"grafana.localhost": "tools"}) == []
