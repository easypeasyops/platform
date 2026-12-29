"""The chaos drill (PT-110; deploy/platform/chaos-drill/): its verdict, and what it may do."""

import importlib.util
import socket
import subprocess
import urllib.error
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "deploy/platform/chaos-drill"
_spec = importlib.util.spec_from_file_location("drill", DIR / "drill.py")
assert _spec is not None
assert _spec.loader is not None
drill: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drill)


def test_a_drill_passes_when_the_alert_fired_and_both_came_back() -> None:
    run = drill.Run(ready=12.0, fired=650.0, restored=650.0, resolved=700.0)
    assert drill.verdict(run) == []


def test_a_drill_whose_alert_never_fired_fails() -> None:
    run = drill.Run(ready=12.0, fired=None, restored=900.0, resolved=None)
    (problem,) = drill.verdict(run)
    assert "ExternalSecretsDown didn't reach Alertmanager" in problem


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ({"ready": None, "fired": 650.0, "resolved": 700.0}, "wasn't Ready"),
        ({"ready": 12.0, "fired": 650.0, "resolved": None}, "didn't resolve"),
    ],
)
def test_a_drill_fails_when_a_step_misses_its_deadline(run: dict[str, Any], expected: str) -> None:
    problems = drill.verdict(drill.Run(**run))
    assert len(problems) == 1
    assert expected in problems[0]


class _Cluster:
    """The cluster and Alertmanager as the drill sees them, with a clock that jumps."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, fires: bool, kill_fails: bool = False):
        self.now = 0.0
        self.calls: list[str] = []
        self.cut = False
        self.fires = fires
        self.kill_fails = kill_fails
        for name in ("cut_scrape", "restore_scrape", "kill_pods", "ready", "alert_active"):
            monkeypatch.setattr(drill, name, getattr(self, name))
        monkeypatch.setattr(drill.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(drill.time, "sleep", self.sleep)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def cut_scrape(self) -> None:
        self.calls.append("cut")
        self.cut = True
        self.cut_at = self.now

    def restore_scrape(self) -> None:
        self.calls.append("restore")
        self.cut = False

    def kill_pods(self) -> None:
        self.calls.append("kill")
        if self.kill_fails:
            raise RuntimeError("the API server said no")

    def ready(self) -> bool:
        return self.now >= 10

    def alert_active(self) -> bool:  # the rule's 10 minutes, and a minute on top
        return self.fires and self.cut and self.now - self.cut_at >= 660


def test_the_drill_fires_the_alert_then_lets_the_scrape_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster = _Cluster(monkeypatch, fires=True)
    run = drill.drill()
    assert cluster.calls == ["cut", "kill", "restore"]
    assert drill.verdict(run) == []
    assert run.ready == 10
    assert run.fired == 660
    assert run.resolved == run.restored == 660 + drill.NOTIFY_HOLD


def test_a_drill_whose_alert_doesnt_fire_fails_and_lets_the_scrape_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cluster = _Cluster(monkeypatch, fires=False)
    run = drill.drill()
    assert cluster.calls == ["cut", "kill", "restore"]
    assert run.fired is None
    assert drill.verdict(run)
    assert not cluster.cut


def test_a_drill_that_breaks_still_lets_the_scrape_back(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = _Cluster(monkeypatch, fires=True, kill_fails=True)
    with pytest.raises(RuntimeError):
        drill.drill()
    assert cluster.calls == ["cut", "kill", "restore"]


def test_the_drill_holds_the_component_down_for_longer_than_the_alert_needs() -> None:
    """The alert needs the controller unscraped for its `for:`; the drill must wait longer,
    for the scrape interval and the evaluation on top."""
    rules = yaml.safe_load(
        (ROOT / "deploy/argocd/platform/files/external-secrets-rules.yaml").read_text()
    )
    (rule,) = [r for g in rules["groups"] for r in g["rules"] if r.get("alert") == drill.ALERT]
    assert rule["for"] == "10m"
    assert "external-secrets-metrics" in rule["expr"]
    assert drill.FIRE_WITHIN >= 10 * 60 + 120


def test_the_drill_holds_the_outage_past_alertmanagers_group_wait() -> None:
    """Let back in sooner, the alert resolves before the group's first flush: no Slack."""
    values = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    group_wait = values["alertmanager"]["config"]["route"]["group_wait"]
    assert group_wait.endswith("s")
    hold: int = drill.NOTIFY_HOLD
    assert hold >= 2 * int(group_wait[:-1])


def _manifests() -> dict[tuple[str, str], dict[str, Any]]:
    out = subprocess.run(
        ["kubectl", "kustomize", str(DIR)], check=True, capture_output=True, text=True
    ).stdout
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(out)}


def test_the_drill_may_touch_only_the_controller() -> None:
    docs = _manifests()
    role = docs[("Role", "chaos-drill")]
    assert role["metadata"]["namespace"] == drill.NAMESPACE
    assert role["rules"] == [
        {
            "apiGroups": ["apps"],
            "resources": ["deployments"],
            "resourceNames": [drill.DEPLOYMENT],
            "verbs": ["get"],
        },
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "delete"]},
        {"apiGroups": ["networking.k8s.io"], "resources": ["networkpolicies"], "verbs": ["create"]},
        {
            "apiGroups": ["networking.k8s.io"],
            "resources": ["networkpolicies"],
            "resourceNames": [drill.POLICY],
            "verbs": ["get", "delete"],
        },
    ]
    # RBAC can't select pods by label, nor say what a create may hold: the policy does, for
    # the drill's account only.
    policy = docs[("ValidatingAdmissionPolicy", "chaos-drill-controller-only")]["spec"]
    (condition,) = policy["matchConditions"]
    assert "system:serviceaccount:monitoring:chaos-drill" in condition["expression"]
    pods, netpol = (v["expression"] for v in policy["validations"])
    key, value = drill.LABEL
    assert f'["{key}"] == "{value}"' in pods
    assert f'{{"{key}": "{value}"}}' in netpol
    assert f'object.metadata.name == "{drill.POLICY}"' in netpol
    assert 'object.spec.policyTypes == ["Ingress"]' in netpol
    binding = docs[("ValidatingAdmissionPolicyBinding", "chaos-drill-controller-only")]
    assert binding["spec"]["validationActions"] == ["Deny"]


def test_the_drill_runs_weekly_once_and_within_its_deadlines() -> None:
    cronjob = _manifests()[("CronJob", "chaos-drill")]["spec"]
    assert cronjob["schedule"] == "0 10 * * 1"
    assert cronjob["concurrencyPolicy"] == "Forbid"
    job = cronjob["jobTemplate"]["spec"]
    assert job["backoffLimit"] == 0
    # The wait for the cluster, and a left policy's removal (up to RESOLVE_WITHIN), come
    # before the drill's own steps.
    steps = drill.FIRE_WITHIN + drill.READY_WITHIN + drill.NOTIFY_HOLD + drill.RESOLVE_WITHIN
    total = drill.REACH_WITHIN + drill.RESOLVE_WITHIN + drill.SETTLE_WITHIN + steps
    assert job["activeDeadlineSeconds"] > total
    pod = job["template"]["spec"]
    assert pod["serviceAccountName"] == "chaos-drill"
    (container,) = pod["containers"]
    assert "@sha256:" in container["image"]
    assert container["args"] == ["python", "-u", "/drill/drill.py"]


def test_age_reads_the_timestamp_as_utc() -> None:
    # The policy the 2026-11-30 drill left, as kubectl showed it 12 hours on.
    assert drill.age("2026-11-30T19:02:38Z", 1796108558.0) == 12 * 3600


class _Start(_Cluster):
    """main()'s checks before the drill, with a policy of `left` seconds old (None: none).

    The cluster's DNS answers from `dns_back` on, and the API server's HTTPS from `api_back`
    (the clock starts at 100): before it a TCP connect passes, the request is refused. The
    controller is Ready from `settled` on."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        left: float | None,
        resolves: bool = True,
        dns_back: float = 0.0,
        api_back: float = 0.0,
        settled: float = 0.0,
    ):
        super().__init__(monkeypatch, fires=True)
        self.now = 100.0
        self.settled = settled
        self.dns_back = dns_back
        self.api_back = api_back
        self.left = left
        self.reached: list[tuple[str, int]] = []
        monkeypatch.setattr(drill.socket, "create_connection", self.connect)
        self.cut = left is not None  # a left policy keeps the alert firing
        self.cut_at = -1e9
        self.resolves = resolves
        monkeypatch.setattr(drill, "policy_age", self.policy_age)
        monkeypatch.setattr(drill, "drill", self.drill)
        monkeypatch.setattr(drill.signal, "signal", lambda *_: None)

    def policy_age(self) -> float | None:
        if self.now < self.api_back:  # the 2026-12-21 run's error
            raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        return self.left

    def ready(self) -> bool:
        return self.now >= self.settled

    def connect(self, address: tuple[str, int], timeout: float) -> socket.socket:
        if self.now < self.dns_back:  # the 2026-12-14 run's error
            raise socket.gaierror(-3, "Try again")
        self.reached.append(address)
        return socket.socket()

    def restore_scrape(self) -> None:
        super().restore_scrape()
        self.cut = not self.resolves  # resolves: unscraped no more

    def drill(self) -> Any:
        self.calls.append("drill")
        return drill.Run(ready=10.0, fired=660.0, restored=720.0, resolved=760.0)


def test_a_stale_policy_is_removed_then_the_drill_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _Start(monkeypatch, left=drill.STALE_AFTER + 1)
    assert drill.main() == 0
    assert start.calls == ["restore", "drill"]


def test_a_young_policy_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _Start(monkeypatch, left=drill.STALE_AFTER - 1)
    assert drill.main() == 1
    assert start.calls == []  # a drill may own it: not removed, no drill


def test_a_removed_policy_whose_alert_stays_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _Start(monkeypatch, left=drill.STALE_AFTER + 1, resolves=False)
    assert drill.main() == 1
    assert start.calls == ["restore"]
    assert start.now >= drill.RESOLVE_WITHIN  # it waited


def test_no_policy_drills_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _Start(monkeypatch, left=None)
    assert drill.main() == 0
    assert start.calls == ["drill"]


def test_a_policy_is_stale_once_no_live_drill_can_own_it() -> None:
    """A live drill is stopped at its deadline and removes its policy on the way out."""
    job = _manifests()[("CronJob", "chaos-drill")]["spec"]["jobTemplate"]["spec"]
    assert job["activeDeadlineSeconds"] <= drill.STALE_AFTER


def test_a_run_on_wake_waits_for_dns_then_drills(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _Start(monkeypatch, left=None, dns_back=160)
    assert drill.main() == 0
    assert start.calls == ["drill"]
    assert 160 <= start.now < 165  # it waited, and no longer than DNS took
    assert start.reached == [
        ("kubernetes.default.svc", 443),
        ("kps-alertmanager.monitoring.svc", 9093),
    ]


def test_a_run_whose_dns_stays_down_touches_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = _Start(monkeypatch, left=None, dns_back=float("inf"))
    assert drill.main() == 1
    assert start.calls == []
    assert 100 + drill.REACH_WITHIN <= start.now <= 100 + drill.REACH_WITHIN + 2
    assert "not starting: kubernetes.default.svc:443 still unreachable after" in (
        capsys.readouterr().out
    )


def test_a_run_on_wake_whose_first_request_is_refused_waits_then_drills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = _Start(monkeypatch, left=None, api_back=130)
    assert drill.main() == 0
    assert start.calls == ["drill"]
    assert 130 <= start.now < 133  # it waited, and no longer than the API server took


def test_a_run_whose_api_server_keeps_refusing_touches_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = _Start(monkeypatch, left=None, api_back=float("inf"))
    assert drill.main() == 1  # no URLError escapes
    assert start.calls == []
    assert 100 + drill.REACH_WITHIN <= start.now <= 100 + drill.REACH_WITHIN + 2
    assert "not starting: kubernetes.default.svc:443 still unreachable after" in (
        capsys.readouterr().out
    )


def test_a_dns_failure_mid_drill_still_fails_it(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = _Cluster(monkeypatch, fires=True)

    def ready() -> bool:
        raise urllib.error.URLError(socket.gaierror(-3, "Try again"))

    monkeypatch.setattr(drill, "ready", ready)
    with pytest.raises(urllib.error.URLError):
        drill.drill()
    assert cluster.calls == ["cut", "kill", "restore"]  # failed, and the scrape is back


def test_a_run_made_up_before_the_controller_is_ready_waits_then_drills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 2026-12-28 run (PT-390): made up a minute after the cluster started, the
    controller Ready minutes later."""
    start = _Start(monkeypatch, left=None, settled=400)
    assert drill.main() == 0
    assert start.calls == ["drill"]
    assert 400 <= start.now < 406  # it waited, and no longer than the controller took


def test_a_run_whose_controller_stays_unready_gives_up_and_touches_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = _Start(monkeypatch, left=None, settled=float("inf"))
    assert drill.main() == 1  # a failed Job, not a success: the week still has no drill
    assert start.calls == []
    assert 100 + drill.SETTLE_WITHIN <= start.now <= 100 + drill.SETTLE_WITHIN + 5
    assert (
        f"not starting: external-secrets/external-secrets isn't Ready after {drill.SETTLE_WITHIN}s"
        in capsys.readouterr().out
    )


def test_a_run_whose_alert_stays_active_gives_up_and_touches_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = _Start(monkeypatch, left=None)
    start.cut = True  # unscraped for another reason: the alert is firing, and stays
    assert drill.main() == 1
    assert start.calls == []
    assert start.now >= 100 + drill.SETTLE_WITHIN
    assert "not starting: ExternalSecretsDown is still active after" in capsys.readouterr().out


def test_a_week_with_no_completed_drill_is_reported() -> None:
    """ChaosDrillMissed (PT-390): the CronJob's last success older than a week and a day,
    in the platform's channel, quiet while a sleep explains it. promtool shows it firing
    (deploy/prometheus/tests/prometheus_test.yaml)."""
    rules = yaml.safe_load(
        (ROOT / "deploy/argocd/platform/files/prometheus-rules.yaml").read_text()
    )
    (rule,) = [
        r for g in rules["groups"] for r in g["rules"] if r.get("alert") == "ChaosDrillMissed"
    ]
    expr = " ".join(rule["expr"].split())
    assert (
        'kube_cronjob_status_last_successful_time{job="kube-state-metrics", '
        'namespace="monitoring", cronjob="chaos-drill"}'
    ) in expr
    assert "> 8 * 86400" in expr  # Monday's run, made up as late as Tuesday morning
    assert "unless on () platform:slept_last_3h == 1" in expr
    assert rule["labels"] == {"severity": "warning"}
    assert rule["annotations"]["runbook_url"] == "docs/RUNBOOK.md#the-chaos-drill"
