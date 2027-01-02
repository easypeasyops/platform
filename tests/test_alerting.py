"""The platform's alerting: its own alert rules (Argo CD, Prometheus, the logs, the front
door, External Secrets, cert-manager, Kyverno, CloudNativePG, Argo Rollouts) and
Alertmanager's routing.

An alert that never fires looks exactly like a healthy system, so:
- every platform alert has a promtool scenario, and the scenarios pass;
- Alertmanager's config (deploy/kind/monitoring-values.yaml) is valid and routes each kind
  of alert to the right receiver (amtool).
An app's own alert rules are tested in the app's repo.
"""

import json
import os
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RULES = sorted((ROOT / "deploy/argocd/platform/files").glob("*-rules.yaml"))
RUNBOOK = ROOT / "docs/RUNBOOK.md"
# Relative to this repo: the platform chart makes it absolute from repoURL (PT-275).
RUNBOOK_URL = "docs/RUNBOOK.md"
PROMTOOL_TESTS = ROOT / "deploy/prometheus/tests"
PROMETHEUS_IMAGE = "prom/prometheus:v3.15.0"
# The Alertmanager that kube-prometheus-stack (deploy/argocd/platform/values.yaml) runs.
ALERTMANAGER_IMAGE = "quay.io/prometheus/alertmanager:v0.34.1"


def _docker() -> None:
    if (
        shutil.which("docker")
        and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
    ):
        return
    if os.environ.get("CI"):
        pytest.fail("Docker is required for the alerting tests in CI")
    pytest.skip("Docker not available")


def test_every_platform_alert_has_a_scenario() -> None:
    alerts = {
        rule["alert"]
        for path in RULES
        for group in yaml.safe_load(path.read_text())["groups"]
        for rule in group["rules"]
        if "alert" in rule
    }
    tested = {
        case["alertname"]
        for path in PROMTOOL_TESTS.glob("*.yaml")
        for test in yaml.safe_load(path.read_text())["tests"]
        for case in test.get("alert_rule_test", [])
        if case["exp_alerts"]  # proven to fire, not only to stay quiet
    }
    assert alerts, "no alerts found"
    assert alerts <= tested, f"alerts never shown to fire: {sorted(alerts - tested)}"


def _anchor(heading: str) -> str:
    """GitHub's anchor for a Markdown heading: lower case, punctuation gone, spaces to -."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def test_every_runbook_link_names_a_heading() -> None:
    anchors = {
        _anchor(line.lstrip("#"))
        for line in RUNBOOK.read_text().splitlines()
        if line.startswith("#")
    }
    links = [
        rule["annotations"]["runbook_url"]
        for path in RULES
        for group in yaml.safe_load(path.read_text())["groups"]
        for rule in group["rules"]
        if "alert" in rule
    ]
    assert links, "no runbook links found"
    for link in links:
        assert link.startswith(RUNBOOK_URL + "#"), f"{link} is not in docs/RUNBOOK.md"
        assert link.split("#", 1)[1] in anchors, f"{link}: no such heading"


def test_the_buffer_alert_knows_the_collectors_cap() -> None:
    """The collector has no metric for its buffer's cap, so the rule spells it out."""
    values = yaml.safe_load((ROOT / "deploy/kind/log-collector-values.yaml").read_text())
    assert [url["maxDiskUsagePerURL"] for url in values["remoteWrite"]] == ["1GiB"]
    rules = yaml.safe_load((ROOT / "deploy/argocd/platform/files/logs-rules.yaml").read_text())
    (rule,) = [
        rule
        for group in rules["groups"]
        for rule in group["rules"]
        if rule["alert"] == "LogCollectorBufferNearlyFull"
    ]
    assert rule["expr"].endswith(f"> 0.8 * {2**30}")
    assert "at 1 GiB" in rule["annotations"]["description"]


def test_the_canary_alert_reads_the_owner_kube_state_metrics_exports() -> None:
    """CanaryAnalysisErrored names the Rollout from the AnalysisRun's owner, a series only
    kube-state-metrics' config makes: its name and labels are what the rule joins on."""
    ksm = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())[
        "kube-state-metrics"
    ]
    assert {
        "apiGroups": ["argoproj.io"],
        "resources": ["analysisruns"],
        "verbs": ["list", "watch"],
    } in ksm["rbac"]["extraRules"]
    (resource,) = [
        r
        for r in ksm["customResourceState"]["config"]["spec"]["resources"]
        if r["groupVersionKind"]["kind"] == "AnalysisRun"
    ]
    assert resource["groupVersionKind"] == {
        "group": "argoproj.io",
        "version": "v1alpha1",
        "kind": "AnalysisRun",
    }
    # The labels the controller's analysis_run_info is joined on, as the rule names them.
    assert resource["labelsFromPath"] == {
        "exported_namespace": ["metadata", "namespace"],
        "analysisrun": ["metadata", "name"],
    }
    (metric,) = resource["metrics"]
    assert metric["each"] == {
        "type": "Info",
        "info": {
            "path": ["metadata", "ownerReferences"],
            "labelsFromPath": {"owner_kind": ["kind"], "owner": ["name"]},
        },
    }
    series = f"{resource['metricNamePrefix']}_{metric['name']}"
    rules = yaml.safe_load(
        (ROOT / "deploy/argocd/platform/files/argo-rollouts-rules.yaml").read_text()
    )
    (rule,) = [
        rule
        for group in rules["groups"]
        for rule in group["rules"]
        if rule["alert"] == "CanaryAnalysisErrored"
    ]
    assert f'{series}{{owner_kind="Rollout"}}, "rollout", "$1", "owner"' in rule["expr"]
    assert "on (exported_namespace, analysisrun) group_left (rollout)" in rule["expr"]


def test_the_policy_alert_reads_the_reports_kube_state_metrics_exports() -> None:
    """RunningPodFailsPolicy reads Kyverno's PolicyReports through a series only
    kube-state-metrics' config makes: its name and labels are what the rule selects on."""
    ksm = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())[
        "kube-state-metrics"
    ]
    assert {
        "apiGroups": ["wgpolicyk8s.io"],
        "resources": ["policyreports"],
        "verbs": ["list", "watch"],
    } in ksm["rbac"]["extraRules"]
    (resource,) = [
        r
        for r in ksm["customResourceState"]["config"]["spec"]["resources"]
        if r["groupVersionKind"]["kind"] == "PolicyReport"
    ]
    assert resource["labelsFromPath"] == {
        "exported_namespace": ["metadata", "namespace"],
        "resource_kind": ["scope", "kind"],
        "resource": ["scope", "name"],
    }
    (metric,) = resource["metrics"]
    assert metric["each"]["info"] == {
        "path": ["results"],
        "labelsFromPath": {"policy": ["policy"], "rule": ["rule"], "result": ["result"]},
    }
    series = f"{resource['metricNamePrefix']}_{metric['name']}"
    rules = yaml.safe_load((ROOT / "deploy/argocd/platform/files/kyverno-rules.yaml").read_text())
    (rule,) = [
        rule
        for group in rules["groups"]
        for rule in group["rules"]
        if rule["alert"] == "RunningPodFailsPolicy"
    ]
    assert f'{series}{{resource_kind="Pod",result="fail"}}' in rule["expr"]


def test_the_stacks_failed_send_alerts_stay_on() -> None:
    """PT-258: a refused Slack token is caught by the stack's own rules, listed in
    /api/problems. Our values must keep them and their group on."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    # The rule group needs Alertmanager, and the metric needs it scraping itself.
    alertmanager = values["alertmanager"]
    assert alertmanager.get("enabled", True)
    assert alertmanager.get("serviceMonitor", {}).get("selfMonitor", True)
    rules = values["defaultRules"]
    assert rules.get("create", True)
    assert rules.get("rules", {}).get("alertmanager", True)
    for alert in ("AlertmanagerFailedToSendAlerts", "AlertmanagerClusterFailedToSendAlerts"):
        assert not rules.get("disabled", {}).get(alert)


@pytest.mark.integration
def test_promtool_scenarios_pass() -> None:
    _docker()
    result = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{ROOT / 'deploy'}:/d:ro", "--entrypoint", "promtool",
         PROMETHEUS_IMAGE, "test", "rules",
         *[f"/d/prometheus/tests/{p.name}" for p in sorted(PROMTOOL_TESTS.glob("*.yaml"))]],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(scope="module")
def alertmanager_config(tmp_path_factory: pytest.TempPathFactory) -> Path:
    _docker()
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    directory = tmp_path_factory.mktemp("alertmanager")
    directory.chmod(0o755)  # the amtool container runs as nobody
    # Where the stack puts them, /etc/alertmanager/config/, is /c/ in the amtool container.
    for name, text in values["alertmanager"]["templateFiles"].items():
        (directory / name).write_text(text)
        (directory / name).chmod(0o644)
    config_values = values["alertmanager"]["config"]
    assert config_values["templates"] == ["/etc/alertmanager/config/*.tmpl"]
    config_values["templates"] = ["/c/*.tmpl"]
    config = directory / "alertmanager.yaml"
    config.write_text(yaml.safe_dump(config_values))
    config.chmod(0o644)
    return config


def _amtool(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "run", "--rm", "-v", f"{config.parent}:/c:ro", "--entrypoint", "amtool",
         ALERTMANAGER_IMAGE, *args],
        capture_output=True,
        text=True,
    )  # fmt: skip


@pytest.mark.integration
def test_alertmanager_config_is_valid(alertmanager_config: Path) -> None:
    result = _amtool(alertmanager_config, "check-config", f"/c/{alertmanager_config.name}")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
@pytest.mark.parametrize(
    ("labels", "receiver"),
    [
        (["namespace=prod", "severity=page"], "pager"),
        (["namespace=prod", "severity=ticket"], "tickets"),
        # Any other app's rules: its environment's channel, #<app>-alerts-<env> (PT-99).
        (["namespace=shortly-staging", "severity=page"], "apps"),
        (["namespace=shortly-prod", "severity=page"], "apps"),
        (["namespace=shortly-prod", "severity=ticket"], "apps"),
        (["namespace=oncall-drill-staging", "severity=ticket"], "apps"),
        # A CronJob's run missed (files/app-workloads-rules.yaml), and the stack's failed
        # Job: to the app's channel.
        (
            ["alertname=CronJobRunMissed", "namespace=oncall-drill-staging", "severity=ticket"],
            "apps",
        ),
        (
            ["alertname=CronJobLastRunFailed", "namespace=shortly-prod", "severity=ticket"],
            "apps",
        ),
        (
            ["alertname=AppScrapeOverSampleLimit", "namespace=shortly-prod", "severity=ticket"],
            "apps",
        ),
        # Only an inhibit rule's source: never sent.
        (
            ["alertname=CronJobRunFailedInhibitor", "namespace=shortly-prod", "severity=none"],
            "null",
        ),
        (["alertname=LaptopSleptInhibitor", "severity=none"], "null"),
        (
            ["alertname=JobFailedInSleepInhibitor", "namespace=shortly-prod", "severity=none"],
            "null",
        ),
        (["alertname=KubeJobFailed", "namespace=shortly-prod", "severity=warning"], "apps"),
        # An app not listed in the `apps` routes (no channels in Slack yet: PT-235) keeps
        # its alerts in Alertmanager, so no send fails.
        (["namespace=onboard-demo-staging", "severity=ticket"], "staging"),
        (["namespace=onboard-demo-prod", "severity=page"], "pager"),
        (["namespace=onboard-demo-prod", "severity=ticket"], "tickets"),
        (
            [
                "alertname=ArgoCDSyncFailed",
                "project=onboard-demo",
                "name=onboard-demo-staging",
                "severity=ticket",
            ],
            "tickets",
        ),
        (["alertname=KubeJobFailed", "namespace=onboard-demo-prod", "severity=warning"], "null"),
        (["alertname=KubeJobFailed", "namespace=servicemonitor-ops", "severity=warning"], "null"),
        # The ops namespaces stay out of it: placeholders, as before.
        (["namespace=servicemonitor-ops", "severity=ticket"], "tickets"),
        (["namespace=servicemonitor-ops", "severity=page"], "pager"),
        (["namespace=prodstaging", "severity=page"], "pager"),  # the regex is anchored
        (["alertname=Watchdog", "severity=none"], "watchdog"),  # the laptop's (PT-14)
        # The on-call drill's refused sends (PT-288).
        (["alertname=OncallDrillSlackRefused", "severity=none"], "drill-refused-slack"),
        # The stack's own alerts: warning and critical on the platform's namespaces, or on
        # none, to the platform's channel; info, and any on an app's namespace, to nobody.
        (["namespace=monitoring", "severity=warning"], "platform"),
        (["namespace=kube-system", "severity=critical"], "platform"),
        (["alertname=KubeAPIDown", "severity=critical"], "platform"),
        (["alertname=KubeAPIServerGarbageCollecting", "severity=warning"], "platform"),
        # The log pipeline's (files/logs-rules.yaml), by the namespace each carries.
        (["alertname=LogsNotArriving", "namespace=monitoring", "severity=warning"], "platform"),
        (["namespace=log-collector", "severity=critical"], "platform"),
        # The provenance canary (files/kyverno-rules.yaml): Kyverno's, though it runs in monitoring.
        (
            ["alertname=ProvenanceCanaryFailing", "namespace=kyverno", "severity=warning"],
            "platform",
        ),
        # A running pod a policy now refuses: a ticket in the pod's namespace, the app's.
        (
            ["alertname=RunningPodFailsPolicy", "namespace=shortly-prod", "severity=ticket"],
            "apps",
        ),
        # A platform pod restarting beyond the wakes (PT-294): a ticket, not the channel.
        (
            ["alertname=PodRestartsBeyondWakes", "namespace=deploybot-ops", "severity=ticket"],
            "tickets",
        ),
        (["namespace=monitoring", "severity=info"], "null"),
        (["alertname=InfoInhibitor", "severity=none"], "null"),
        (["namespace=shortly-prod", "severity=critical"], "null"),
        (["namespace=shortly-prod", "severity=warning"], "null"),
        (["project=shortly", "name=shortly-prod", "severity=ticket"], "tickets"),
        # The front door's, whichever app's route: the platform's. The route's namespace is
        # in route_namespace, not namespace, so the apps' routes don't take it.
        (
            [
                "alertname=FrontDoorRouteWithoutBackend",
                "route_namespace=shortly-staging",
                "route=shortly",
                "severity=ticket",
            ],
            "platform",
        ),
        # The front door down: the proxies (critical) and the controller, no route_namespace.
        (
            ["alertname=FrontDoorDown", "namespace=envoy-gateway-system", "severity=critical"],
            "platform",
        ),
        (
            [
                "alertname=FrontDoorControllerDown",
                "namespace=envoy-gateway-system",
                "severity=warning",
            ],
            "platform",
        ),
        # Argo Rollouts' on an app's canary: the platform's, not the app's channel. The
        # Rollout's namespace is in exported_namespace.
        (
            [
                "alertname=CanaryAnalysisErrored",
                "namespace=argo-rollouts",
                "exported_namespace=shortly-prod",
                "severity=warning",
            ],
            "platform",
        ),
        (
            [
                "alertname=CanaryPausedTooLong",
                "namespace=argo-rollouts",
                "exported_namespace=shortly-prod",
                "severity=warning",
            ],
            "platform",
        ),
        (
            [
                "alertname=ArgoRolloutsReconcileFailing",
                "namespace=argo-rollouts",
                "exported_namespace=shortly-prod",
                "kind=Rollout",
                "severity=warning",
            ],
            "platform",
        ),
        # The front door's probes: by name, whichever app's hostname.
        (
            [
                "alertname=FrontDoorProbeFailing",
                "hostname=shortly.localhost",
                "listener=http",
                "severity=ticket",
            ],
            "platform",
        ),
        # The platform's own: Argo CD down (no project) and on the platform's Applications.
        (["alertname=ArgoCDDown", "severity=ticket"], "platform"),
        (["alertname=ArgoCDCantReachGit", "severity=ticket"], "platform"),
        (["alertname=ArgoCDRepoServerDown", "severity=ticket"], "platform"),
        (["alertname=ArgoCDApplicationSetDown", "severity=ticket"], "platform"),
        (
            [
                "alertname=ArgoCDAppUnhealthy",
                "project=platform",
                "name=monitoring",
                "severity=ticket",
            ],
            "platform",
        ),
        (
            ["alertname=ArgoCDSyncFailed", "project=apps", "name=apps", "severity=ticket"],
            "platform",
        ),
        (
            [
                "alertname=ArgoCDSyncFailed",
                "project=shortly",
                "name=shortly-prod",
                "severity=ticket",
            ],
            "apps",
        ),
        (
            [
                "alertname=ArgoCDAppUnhealthy",
                "project=oncall-drill",
                "name=oncall-drill-staging",
                "severity=ticket",
            ],
            "apps",
        ),
        (
            [
                "alertname=ArgoCDSyncFailed",
                "project=servicemonitor",
                "name=servicemonitor-ops",
                "severity=ticket",
            ],
            "tickets",
        ),
    ],
)
def test_alerts_route_to_the_right_receiver(
    alertmanager_config: Path, labels: list[str], receiver: str
) -> None:
    result = _amtool(
        alertmanager_config,
        "config", "routes", "test", f"--config.file=/c/{alertmanager_config.name}",
        f"--verify.receivers={receiver}", *labels,
    )  # fmt: skip
    assert result.returncode == 0, f"{labels} -> {result.stdout.strip()}, want {receiver}"


Labels = dict[str, str]
SLEPT = {"alertname": "LaptopSleptInhibitor", "severity": "none"}
# A Job that failed in a sleep, as JobFailedInSleepInhibitor names it (its own namespace).
RUN = {"namespace": "shortly-prod", "job_name": "shortly-cleanup-1"}
DRILL = {"namespace": "restore-drill", "job_name": "drill-shortly-prod-1"}
RUN_FAILED = {"alertname": "JobFailedInSleepInhibitor", "severity": "none", **RUN}
DRILL_FAILED = {"alertname": "JobFailedInSleepInhibitor", "severity": "none", **DRILL}


def _alert(name: str, severity: str, **labels: str) -> Labels:
    return {"alertname": name, "severity": severity, **labels}


# Every alert that says a job failed, ran late or didn't run, with the labels it fires with:
# what a sleep holds back (PT-354). CronJobRunMissed, DatabaseBackupTooOld and shortly's
# ShortlyCleanupNotRunning read platform:slept_last_3h in their own expressions.
SLEEP_HOLDS_BACK = [
    _alert("CronJobLastRunFailed", "ticket", cronjob="shortly-cleanup", **RUN),
    _alert("DatabaseRestoreDrillFailed", "warning", namespace="cnpg-system",
           exported_namespace="shortly-prod", job_name=DRILL["job_name"]),
    _alert("KubeJobFailed", "warning", namespace="monitoring", job_name="chaos-drill-1"),
    _alert("KubeJobNotCompleted", "warning", namespace="monitoring", job_name="chaos-drill-1"),
    _alert("ShortlyBackupNotRunning", "ticket", namespace="shortly-prod"),
    # Not a job's: a dozing laptop answers slowly (PT-386).
    _alert("ServicemonitorLatencyBudgetBurn", "ticket", namespace="servicemonitor-ops",
           slo="servicemonitor-latency"),
]  # fmt: skip
HELD = [
    *[([SLEPT], alert) for alert in SLEEP_HOLDS_BACK],
    # The signal is 0 (a short sleep, or 2h15m after a long one): each failed Job's own.
    ([RUN_FAILED], _alert("KubeJobFailed", "warning", **RUN)),
    ([RUN_FAILED], _alert("CronJobLastRunFailed", "ticket", **RUN)),
    ([DRILL_FAILED], _alert("DatabaseRestoreDrillFailed", "warning", namespace="cnpg-system",
                            job_name=DRILL["job_name"])),
]  # fmt: skip
SENT = [
    # Awake: nothing holds any of them back.
    *[([], alert) for alert in SLEEP_HOLDS_BACK],
    # Another Job than the one that failed in the sleep.
    ([RUN_FAILED], _alert("KubeJobFailed", "warning", namespace="shortly-prod", job_name="x")),
    (
        [RUN_FAILED],
        _alert("KubeJobFailed", "warning", namespace="shortly-staging", job_name=RUN["job_name"]),
    ),
    ([RUN_FAILED], _alert("DatabaseRestoreDrillFailed", "warning", job_name=RUN["job_name"])),
    ([RUN_FAILED], _alert("KubeJobFailed", "page", **RUN)),
    # Down now, or a page: said whatever the laptop did.
    ([SLEPT], _alert("ShortlyBackupNotRunning", "page", namespace="shortly-prod")),
    ([SLEPT], _alert("KubeJobFailed", "critical", namespace="monitoring", job_name="x")),
    ([SLEPT], _alert("ShortlyDown", "page", namespace="shortly-prod")),
    ([SLEPT], _alert("ServicemonitorLatencyBudgetBurn", "page", namespace="servicemonitor-ops")),
    (
        [SLEPT],
        _alert("ServicemonitorAvailabilityBudgetBurn", "ticket", namespace="servicemonitor-ops"),
    ),
    ([SLEPT], _alert("ShortlyLatencyBudgetBurn", "ticket", namespace="shortly-prod")),
    ([SLEPT], _alert("CloudNativePGOperatorDown", "warning", namespace="cnpg-system")),
    ([SLEPT], _alert("DatabaseArchivingFailing", "warning", namespace="cnpg-system")),
    ([SLEPT], _alert("ProvenanceCanaryFailing", "warning", namespace="kyverno")),
    ([SLEPT], _alert("KubeAPIServerGarbageCollecting", "warning")),
]


def _matches(matchers: list[str], labels: Labels) -> bool:
    """Whether Alertmanager's matchers all match (its regexes are anchored)."""
    for matcher in matchers:
        found = re.fullmatch(r'(\w+)\s*(=~|!~|!=|=)\s*"(.*)"', matcher)
        assert found, matcher
        name, op, want = found.groups()
        value = labels.get(name, "")
        hit = bool(re.fullmatch(want, value)) if "~" in op else value == want
        if hit == op.startswith("!"):
            return False
    return True


@pytest.mark.parametrize(
    ("others", "alert", "held"),
    [*[(o, a, True) for o, a in HELD], *[(o, a, False) for o, a in SENT]],
)
def test_a_sleep_holds_back_the_job_alerts_only(
    others: list[Labels], alert: Labels, held: bool
) -> None:
    """The inhibit rules read as Alertmanager reads them, without Docker; the test below asks
    Alertmanager itself."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    assert held == any(
        _matches(rule["source_matchers"], other)
        and _matches(rule["target_matchers"], alert)
        and all(other.get(k, "") == alert.get(k, "") for k in rule.get("equal", []))
        for rule in values["alertmanager"]["config"]["inhibit_rules"]
        for other in others
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "asleep", [pytest.param(True, id="held-by-signal"), pytest.param(False, id="held-by-job")]
)
def test_alertmanager_holds_back_the_job_alerts_after_a_sleep(
    alertmanager_config: Path, asleep: bool
) -> None:
    """A running Alertmanager, with the alerts of one moment posted to it: which it inhibits."""
    sources = [SLEPT] if asleep else [RUN_FAILED, DRILL_FAILED]
    held = [a for o, a in HELD if (o == [SLEPT]) == asleep]
    sent = [a for o, a in SENT if o and (o == [SLEPT]) == asleep]
    name = f"test-alertmanager-{os.getpid()}-{asleep}".lower()
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-v", f"{alertmanager_config.parent}:/c:ro",
         ALERTMANAGER_IMAGE, f"--config.file=/c/{alertmanager_config.name}",
         "--storage.path=/tmp", "--cluster.listen-address="],
        check=True, capture_output=True,
    )  # fmt: skip

    def api(*args: str) -> str:
        return subprocess.run(
            ["docker", "exec", name, "wget", "-qO-", *args, "http://localhost:9093/api/v2/alerts"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    try:
        body = json.dumps([{"labels": a} for a in [*sources, *held, *sent]])
        for attempt in range(30):  # until it listens
            try:
                api("--header=Content-Type: application/json", f"--post-data={body}")
                break
            except subprocess.CalledProcessError:
                if attempt == 29:
                    raise
                time.sleep(1)
        # Alertmanager may work out what is held back only at a group's first flush, 30s in.
        for _ in range(60):
            alerts = json.loads(api())
            inhibited = [a["labels"] for a in alerts if a["status"]["inhibitedBy"]]
            if len(inhibited) >= len(held):
                break
            time.sleep(1)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    assert len(alerts) == len(sources) + len(held) + len(sent)
    assert sorted(map(str, map(sorted, (a.items() for a in inhibited)))) == sorted(
        map(str, map(sorted, (a.items() for a in held)))
    )


def apps_routes_apps(values_text: str) -> list[str]:
    """The apps the three `apps` routes list, checked to agree and be sorted (PT-235); also
    run on the routes new-app.py writes (tests/test_new_app.py)."""
    values = yaml.safe_load(values_text)
    routes = values["alertmanager"]["config"]["route"]["routes"]
    lists = [
        found[1]
        for route in routes
        if route["receiver"] == "apps"
        for matcher in route["matchers"]
        if (
            found := re.fullmatch(
                r'(?:namespace|name) =~ "\(([a-z0-9|-]+)\)-\(prod\|staging\)"', matcher
            )
        )
    ]
    assert len(lists) == 3, lists
    assert len(set(lists)) == 1, lists
    apps = lists[0].split("|")
    assert apps == sorted(apps)
    return apps


def test_the_apps_routes_list_the_same_apps() -> None:
    """Only listed apps go to #<app>-alerts-<env> (PT-235): a channel Slack doesn't have
    fails every send, and the stack's AlertmanagerClusterFailedToSendAlerts is critical.
    The three `apps` routes list the same apps, so an app that adds itself to one route
    and not the others fails here."""
    values = (ROOT / "deploy/kind/monitoring-values.yaml").read_text()
    assert "shortly" in apps_routes_apps(values)


def test_the_stack_route_names_every_platform_namespace() -> None:
    """A namespace the platform chart deploys to, missing from the route, alerts nobody."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    (matcher,) = [
        matcher
        for route in values["alertmanager"]["config"]["route"]["routes"]
        for matcher in route["matchers"]
        if route["receiver"] == "platform" and matcher.startswith("namespace")
    ]
    routed = set(matcher.split('"')[1].split("|"))
    deployed = {
        name
        for path in (ROOT / "deploy/argocd/platform").rglob("*.yaml")
        for name in re.findall(r"^\s*namespace: ([a-z0-9-]+)$", path.read_text(), re.M)
    }
    assert deployed, "no namespaces found"
    assert deployed <= routed, f"not in the platform's route: {sorted(deployed - routed)}"


def _slack(config: Path, data: dict[str, Any], who: str = "apps") -> str:
    """The apps' (or the platform's) Slack title and text for this notification."""
    (config.parent / "data.json").write_text(json.dumps(data))
    (config.parent / "data.json").chmod(0o644)
    text = f'{{{{ template "{who}.slack.title" . }}}}\n{{{{ template "{who}.slack.text" . }}}}'
    result = _amtool(
        config,
        "template", "render", "--template.glob=/c/*.tmpl", f"--template.text={text}",
        "--template.data=/c/data.json",
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


FIRED = datetime(2026, 11, 14, 3, 4, 5, tzinfo=UTC)
QUERY = "http://prometheus.localhost:8090/graph?g0.expr=up&g0.tab=1"


def _notification(
    receiver: str,
    status: str,
    labels: dict[str, str],
    description: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, Any]:
    annotations = {"summary": "The API is down", "runbook_url": "https://example.test#x"}
    if description:
        annotations["description"] = description
    alert = {
        "status": status,
        "labels": {"alertname": "AipostitApiDown", **labels},
        "annotations": {**annotations, **(extra or {})},
        "startsAt": FIRED.isoformat(),
        "generatorURL": QUERY,
    }
    return {
        "receiver": receiver,
        "status": status,
        "alerts": [alert],
        "groupLabels": {},
        "commonLabels": alert["labels"],
        "commonAnnotations": alert["annotations"],
        "externalURL": "http://alertmanager.localhost:8090",
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    ("status", "labels", "title"),
    [
        ("firing", {"namespace": "java-hello-prod", "severity": "ticket"},
         "🟡 AipostitApiDown in java-hello-prod"),
        ("resolved", {"namespace": "java-hello-prod", "severity": "page"},
         "🔴 RESOLVED AipostitApiDown in java-hello-prod"),
        ("firing", {"name": "java-hello-prod", "severity": "ticket"},
         "🟡 AipostitApiDown in java-hello-prod"),
    ],
)  # fmt: skip
def test_other_messages_never_notify_the_channel(
    alertmanager_config: Path, status: str, labels: dict[str, str], title: str
) -> None:
    message = _slack(alertmanager_config, _notification("apps", status, labels))
    assert message.startswith(title + "\n"), message
    assert "<!channel>" not in message


@pytest.mark.integration
@pytest.mark.parametrize(
    ("labels", "title"),
    [
        ({"alertname": "ArgoCDAppUnhealthy", "name": "monitoring", "project": "platform"},
         "🟡 ArgoCDAppUnhealthy on monitoring"),
        ({"alertname": "ArgoCDDown"}, "🟡 ArgoCDDown"),
        # The front door's: the route is in the summary (front_door_test.yaml), below.
        ({"alertname": "FrontDoorRouteWithoutBackend", "route_namespace": "aipostit-staging",
          "route": "aipostit"}, "🟡 FrontDoorRouteWithoutBackend"),
        # The probes': the hostname is in the summary (front_door_probes_test.yaml).
        ({"alertname": "FrontDoorProbeFailing", "hostname": "aipostit.localhost",
          "listener": "http"}, "🟡 FrontDoorProbeFailing"),
    ],
)  # fmt: skip
def test_a_platform_message_names_the_alert_and_its_application(
    alertmanager_config: Path, labels: dict[str, str], title: str
) -> None:
    data = _notification("platform", "firing", {**labels, "severity": "ticket"})
    message = _slack(alertmanager_config, data, "platform")
    assert message.startswith(title + "\n"), message
    assert "• The API is down" in message  # a ticket's summary, which names what it is about
    assert "<!channel>" not in message
    assert "<https://example.test#x|Runbook>" in message


@pytest.mark.integration
@pytest.mark.parametrize(
    ("labels", "title"),
    [
        ({"alertname": "KubePodCrashLooping", "namespace": "monitoring", "severity": "warning"},
         "🟡 KubePodCrashLooping in monitoring"),
        ({"alertname": "KubeAPIDown", "severity": "critical"}, "🔴 KubeAPIDown"),
    ],
)  # fmt: skip
def test_a_stack_message_says_where_and_gives_the_description(
    alertmanager_config: Path, labels: dict[str, str], title: str
) -> None:
    data = _notification("platform", "firing", labels, "Pod monitoring/grafana-0 is waiting")
    message = _slack(alertmanager_config, data, "platform")
    assert message.startswith(title + "\n"), message
    assert "• Pod monitoring/grafana-0 is waiting" in message
    assert "The API is down" not in message  # the summary alone doesn't say which pod
    assert "<!channel>" not in message


@pytest.mark.integration
def test_an_argo_cd_message_keeps_its_summary(alertmanager_config: Path) -> None:
    labels = {"alertname": "ArgoCDAppUnhealthy", "name": "monitoring", "severity": "ticket"}
    data = _notification("platform", "firing", labels, "Argo CD reports it as not working")
    message = _slack(alertmanager_config, data, "platform")
    assert "• The API is down" in message
    assert "Argo CD reports" not in message


def _links(message: str) -> dict[str, str]:
    """The message's links, by their text."""
    return {text: url for url, text in re.findall(r"<([^|>]+)\|([^>]+)>", message)}


def _ms(at: datetime) -> str:
    return str(int(at.timestamp() * 1000))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("who", "labels", "extra", "namespace", "words", "dashboard"),
    [
        # An alert with a namespace: that namespace's logs.
        ("apps", {"namespace": "java-hello-prod", "severity": "page"}, {},
         "java-hello-prod", "", None),
        # The Certificate's or the ExternalSecret's own namespace, not the exporter's.
        ("platform", {"alertname": "ExternalSecretNotSyncing", "namespace": "external-secrets",
                      "exported_namespace": "backups", "severity": "warning"}, {},
         "backups", "", None),
        # An Application's name only (Argo CD's): Argo CD's lines that name it.
        ("apps", {"alertname": "ArgoCDSyncFailed", "project": "java-hello",
                  "name": "java-hello-staging", "severity": "ticket"}, {},
         "argocd", ' "java-hello-staging"', None),
        # The front door's: the route's namespace, and the rule's dashboard.
        ("platform", {"alertname": "FrontDoorRouteWithoutBackend",
                      "route_namespace": "aipostit-staging", "route": "aipostit",
                      "severity": "ticket"}, {"dashboard_url": "/d/front-door"},
         "aipostit-staging", "", "/d/front-door"),
    ],
)  # fmt: skip
def test_a_firing_message_links_to_the_evidence(
    alertmanager_config: Path,
    who: str,
    labels: dict[str, str],
    extra: dict[str, str],
    namespace: str,
    words: str,
    dashboard: str | None,
) -> None:
    data = _notification(f"{who}-x", "firing", labels, extra=extra)
    links = _links(_slack(alertmanager_config, data, who))
    expected = {"Runbook", "Query", "Logs", "Silence"} | ({"Dashboard"} if dashboard else set())
    assert set(links) == expected, links

    # The expression, at the moment it fired.
    assert links["Query"] == QUERY + "&g0.moment_input=2026-11-14+03%3A04%3A05"

    # The namespace's logs, from an hour before it fired to half an hour after.
    logs = urlsplit(links["Logs"])
    assert f"{logs.scheme}://{logs.netloc}{logs.path}" == "http://grafana.localhost:8090/explore"
    (pane,) = json.loads(parse_qs(logs.query)["panes"][0]).values()
    assert pane["datasource"] == "victorialogs"
    (query,) = pane["queries"]
    assert query["datasource"] == {"type": "victoriametrics-logs-datasource",
                                   "uid": "victorialogs"}  # fmt: skip
    assert query["expr"] == f'{{kubernetes.pod_namespace="{namespace}"}}{words}'
    window = {"from": _ms(FIRED - timedelta(hours=1)), "to": _ms(FIRED + timedelta(minutes=30))}
    assert pane["range"] == window

    if dashboard:
        assert links["Dashboard"] == (
            f"http://grafana.localhost:8090{dashboard}?from={window['from']}&to={window['to']}"
        )

    # A new silence, filled in with the alert's labels.
    base, _, fragment = links["Silence"].partition("#")
    assert base == "http://alertmanager.localhost:8090/"
    path, _, query_string = fragment.partition("?")
    assert path == "/silences/new"
    matchers = parse_qs(query_string)["filter"][0]
    assert matchers[0] + matchers[-1] == "{}", matchers
    want = {"alertname": data["alerts"][0]["labels"]["alertname"], **labels}
    assert set(matchers[1:-1].split(",")) == {f'{k}="{v}"' for k, v in want.items()}


@pytest.mark.integration
def test_an_slo_alert_links_to_why_it_fires(alertmanager_config: Path) -> None:
    labels = {"namespace": "shortly-prod", "slo": "redirect-latency", "severity": "ticket"}
    message = _slack(alertmanager_config, _notification("apps", "firing", labels))
    link = urlsplit(_links(message)["Dashboard"])
    assert (
        f"{link.scheme}://{link.netloc}{link.path}" == "http://grafana.localhost:8090/d/slo-alert"
    )
    assert parse_qs(link.query) == {
        **{f"var-{k}": [v] for k, v in labels.items()},
        "from": [_ms(FIRED - timedelta(hours=6))],
        "to": ["now"],
    }


@pytest.mark.integration
@pytest.mark.parametrize("who", ["apps", "platform"])
def test_a_resolved_message_keeps_only_the_runbook(alertmanager_config: Path, who: str) -> None:
    labels = {"namespace": "aipostit-prod", "severity": "page"}
    data = _notification(f"{who}-x", "resolved", labels, extra={"dashboard_url": "/d/x"})
    assert set(_links(_slack(alertmanager_config, data, who))) == {"Runbook"}


def test_the_links_use_grafanas_address() -> None:
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    root_url = values["grafana"]["grafana.ini"]["server"]["root_url"]
    links = values["alertmanager"]["templateFiles"]["links-slack.tmpl"]
    assert f'{{{{ define "slack.grafana" }}}}{root_url}{{{{ end }}}}' in links


@pytest.mark.integration
@pytest.mark.parametrize(
    ("labels", "channel"),
    [
        ({"namespace": "java-hello-prod"}, "#java-hello-alerts-prod"),
        ({"namespace": "rust-hello-staging"}, "#rust-hello-alerts-staging"),
        ({"namespace": "my-app-staging"}, "#my-app-alerts-staging"),  # only the last -<env>
        ({"name": "java-hello-staging", "project": "java-hello"}, "#java-hello-alerts-staging"),
    ],
)
def test_an_apps_channel_comes_from_its_namespace_or_application(
    alertmanager_config: Path, labels: dict[str, str], channel: str
) -> None:
    data = _notification("apps", "firing", {"severity": "ticket", **labels})
    (alertmanager_config.parent / "data.json").write_text(json.dumps(data))
    (alertmanager_config.parent / "data.json").chmod(0o644)
    result = _amtool(
        alertmanager_config,
        "template", "render", "--template.glob=/c/*.tmpl",
        '--template.text={{ template "apps.slack.channel" . }}', "--template.data=/c/data.json",
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == channel


@pytest.mark.integration
@pytest.mark.parametrize(
    ("namespace", "notifies"), [("java-hello-prod", True), ("java-hello-staging", False)]
)
def test_an_apps_page_notifies_its_channel_in_prod_only(
    alertmanager_config: Path, namespace: str, notifies: bool
) -> None:
    labels = {"namespace": namespace, "severity": "page"}
    message = _slack(alertmanager_config, _notification("apps", "firing", labels), "apps")
    assert message.startswith(f"🔴 AipostitApiDown in {namespace}\n"), message
    assert ("<!channel>" in message) == notifies, message
    assert "<https://example.test#x|Runbook>" in message


@pytest.mark.integration
def test_a_failed_job_message_names_the_job(alertmanager_config: Path) -> None:
    """KubeJobFailed: its summary names no Job, its description does."""
    data = _notification(
        "apps",
        "firing",
        {"alertname": "KubeJobFailed", "namespace": "java-hello-prod", "severity": "warning"},
        description="Job java-hello-prod/java-hello-purge-1 failed to complete.",
    )
    message = _slack(alertmanager_config, data, "apps")
    assert message.startswith("🟡 KubeJobFailed in java-hello-prod\n"), message
    assert "• Job java-hello-prod/java-hello-purge-1 failed to complete." in message
    assert "<!channel>" not in message


def test_kube_state_metrics_says_how_many_instances_a_database_should_have() -> None:
    """PT-359: no other series does, so one instance of two missing would look complete. With
    the hibernation annotation of a suspended app, whose instances are stopped on purpose."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    ksm = values["kube-state-metrics"]
    (rule,) = [r for r in ksm["rbac"]["extraRules"] if r["apiGroups"] == ["postgresql.cnpg.io"]]
    assert "clusters" in rule["resources"]
    assert rule["verbs"] == ["list", "watch"]
    (resource,) = [
        r
        for r in ksm["customResourceState"]["config"]["spec"]["resources"]
        if r["groupVersionKind"]
        == {"group": "postgresql.cnpg.io", "version": "v1", "kind": "Cluster"}
    ]
    assert resource["labelsFromPath"] == {
        "exported_namespace": ["metadata", "namespace"],
        "cluster": ["metadata", "name"],
        "hibernation": ["metadata", "annotations", "cnpg.io/hibernation"],
    }
    (metric,) = resource["metrics"]
    assert f"{resource['metricNamePrefix']}_{metric['name']}" == "cnpg_cluster_spec_instances"
    assert metric["each"] == {"type": "Gauge", "gauge": {"path": ["spec", "instances"]}}
