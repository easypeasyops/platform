"""The chaos drill (PT-110; docs/RUNBOOK.md, The chaos drill).

Kills one platform pod and checks that the component comes back and that its alert fires
and resolves, each within a deadline. Prints the times; exits 1 if any step missed its
deadline.

The component is the External Secrets controller: while it is away nothing is refreshed,
but every Secret keeps its value and nothing that runs notices. Its alert,
ExternalSecretsDown, needs the controller unscraped for 10 minutes, and the Deployment
replaces a deleted pod in seconds. So the drill cuts the scrape for as long as the alert
needs: a NetworkPolicy that lets nothing in to the controller's pods (the controller only
makes connections, it serves none but its metrics), then one delete, so the new pod starts
behind it. Deleting each new pod instead churned 3-4 pods a second and most of the node's
CPU (run 1, 2026-11-19). Argo CD doesn't track the policy, and the Deployment is never
changed. The drill removes the policy when it stops, SIGTERM included. Only a drill killed
outright (the node lost, 2026-11-30) leaves it, and the alert firing: the next run removes a
policy older than the Job's deadline, which no live drill can own, waits for the alert to
resolve, then drills (PT-127). A younger one may be a drill still running (one started by
hand skips the CronJob's Forbid): the run leaves it and refuses.

A Monday the laptop slept through runs on wake, before the cluster's DNS is back: the
2026-12-14 run failed on its first call (`[Errno -3] Try again`). So the drill first waits,
up to REACH_WITHIN, for the API server and Alertmanager to take a connection, as the canaries
do (PT-212), and for the API server to answer its first request: on 2026-12-21 it took the
connection, then refused the first GET (`[Errno 111] Connection refused`, PT-346). After that
a DNS or API failure fails the drill (PT-272).

A run made up right after the cluster starts finds the controller not Ready yet: the
2026-12-28 run, made a minute after the node came back, exited on its first look, and the
week had no drill (PT-390). So the drill waits, up to SETTLE_WITHIN, for the controller to
be Ready and its alert quiet, then drills. Still not so at the limit, it touches nothing and
fails: the component is down, which is a finding, and the week counts as one with no drill
(ChaosDrillMissed, deploy/argocd/platform/files/prometheus-rules.yaml).

Runs in the cluster (the CronJob beside this file), with the standard library only.
"""

import calendar
import json
import os
import signal
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

NAMESPACE = "external-secrets"
DEPLOYMENT = "external-secrets"
LABEL = ("app.kubernetes.io/name", "external-secrets")  # the controller's pods, only
POLICY = "chaos-drill"  # the NetworkPolicy that cuts the scrape
ALERT = "ExternalSecretsDown"  # for: 10m (deploy/argocd/platform/files/external-secrets-rules.yaml)
ALERTMANAGER = "http://kps-alertmanager.monitoring.svc:9093"
API = "https://kubernetes.default.svc"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"

# Deadlines, in seconds. Firing: the rule's 10 minutes, plus the 30 s scrape (and its 25 s
# timeout), the 15 s evaluation and Alertmanager's receipt, with room. Overridable to show a
# failing drill.
FIRE_WITHIN = int(os.environ.get("DRILL_FIRE_WITHIN", "900"))
READY_WITHIN = 300  # the new pod scheduled, started and Ready
RESOLVE_WITHIN = 300  # scraped again (30 s), evaluated (15 s), resolved in Alertmanager
# Fired, the outage goes on this long before the scrape is let back in: past Alertmanager's
# group_wait (30 s), so Slack gets the firing message. Let back in at once, the alert
# resolved before the group's first flush and nothing reached Slack (2026-11-24).
NOTIFY_HOLD = 60
REACH_WITHIN = 120  # DNS and the API server back after a wake (CoreDNS restarts first)
SETTLE_WITHIN = 900  # the controller Ready and its alert quiet after a cluster start (PT-390)
# The Job's activeDeadlineSeconds: a drill this old has been stopped, its policy with it, so
# a policy older than this was left by one that died.
STALE_AFTER = 3300


@dataclass
class Run:
    """Seconds from the delete; None: it didn't happen before its deadline."""

    ready: float | None = None
    fired: float | None = None
    restored: float | None = None  # the scrape let back in
    resolved: float | None = None


def verdict(run: Run) -> list[str]:
    """What went wrong; empty when the drill passed."""
    problems = []
    if run.ready is None:
        problems.append(f"{NAMESPACE}/{DEPLOYMENT} wasn't Ready within {READY_WITHIN}s")
    if run.fired is None:
        problems.append(f"{ALERT} didn't reach Alertmanager within {FIRE_WITHIN}s of the outage")
    elif run.resolved is None:
        problems.append(f"{ALERT} didn't resolve within {RESOLVE_WITHIN}s of the scrape restored")
    return problems


def report(run: Run) -> str:
    def at(t: float | None) -> str:
        return "never" if t is None else f"{t:.0f}s"

    return (
        f"{DEPLOYMENT} Ready at {at(run.ready)}, {ALERT} fired at {at(run.fired)}, "
        f"scrape restored at {at(run.restored)}, alert resolved at {at(run.resolved)} "
        "(seconds from the pod's delete)"
    )


def _kube(method: str, path: str, body: Any = None) -> Any:
    with open(f"{SA}/token") as f:
        token = f.read()
    request = urllib.request.Request(  # noqa: S310 (the API server's fixed https URL)
        API + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    context = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    with urllib.request.urlopen(request, timeout=30, context=context) as response:  # noqa: S310
        return json.load(response)


def unreachable(deadline: float) -> str | None:
    """Wait, until `deadline`, for the API server and Alertmanager to take a connection.

    None once both do; else what is still unreachable."""
    for url in (API, ALERTMANAGER):
        parts = urllib.parse.urlsplit(url)
        address = (str(parts.hostname), parts.port or 443)
        while True:
            try:
                socket.create_connection(address, timeout=5).close()
                break
            except OSError as e:  # socket.gaierror too: DNS not back
                if time.monotonic() >= deadline:
                    return f"{address[0]}:{address[1]} still unreachable after {REACH_WITHIN}s: {e}"
                time.sleep(2)
    return None


def alert_active() -> bool:
    query = urllib.parse.urlencode({"filter": f'alertname="{ALERT}"'})
    url = f"{ALERTMANAGER}/api/v2/alerts?{query}"
    with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 (fixed http URL)
        return bool(json.load(response))


def ready() -> bool:
    d = _kube("GET", f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{DEPLOYMENT}")
    want = d["spec"].get("replicas", 1)
    return bool(want >= 1 and d["status"].get("readyReplicas", 0) >= want)


def policy_age() -> float | None:
    """Seconds since the policy was made; None: there is none."""
    try:
        policy = _kube(
            "GET", f"/apis/networking.k8s.io/v1/namespaces/{NAMESPACE}/networkpolicies/{POLICY}"
        )
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return age(policy["metadata"]["creationTimestamp"], time.time())


def age(created: str, now: float) -> float:
    """Seconds from an object's creationTimestamp (UTC, e.g. 2026-11-30T19:02:38Z) to `now`."""
    return now - calendar.timegm(time.strptime(created, "%Y-%m-%dT%H:%M:%SZ"))


def cut_scrape() -> None:
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": POLICY, "labels": {"app.kubernetes.io/name": "chaos-drill"}},
        "spec": {"podSelector": {"matchLabels": dict([LABEL])}, "policyTypes": ["Ingress"]},
    }
    _kube("POST", f"/apis/networking.k8s.io/v1/namespaces/{NAMESPACE}/networkpolicies", policy)


def restore_scrape() -> None:
    try:
        _kube(
            "DELETE", f"/apis/networking.k8s.io/v1/namespaces/{NAMESPACE}/networkpolicies/{POLICY}"
        )
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def kill_pods() -> None:
    selector = urllib.parse.urlencode({"labelSelector": "=".join(LABEL)})
    pods = _kube("GET", f"/api/v1/namespaces/{NAMESPACE}/pods?{selector}")["items"]
    for pod in pods:
        _kube("DELETE", f"/api/v1/namespaces/{NAMESPACE}/pods/{pod['metadata']['name']}")


def unsettled() -> str | None:
    """Why the drill can't start yet; None when the controller is Ready and its alert quiet."""
    if not ready():
        return f"{NAMESPACE}/{DEPLOYMENT} isn't Ready"
    if alert_active():
        return f"{ALERT} is still active"
    return None


def wait_for(check: Callable[[], bool], within: int, start: float) -> float | None:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if check():
            return time.monotonic() - start
        time.sleep(5)
    return None


def drill() -> Run:
    run = Run()
    cut_scrape()
    start = time.monotonic()
    try:
        kill_pods()
        run.ready = wait_for(ready, READY_WITHIN, start)
        run.fired = wait_for(alert_active, max(0, FIRE_WITHIN - int(run.ready or 0)), start)
        if run.fired is not None:
            time.sleep(NOTIFY_HOLD)
    finally:  # whatever happened, Prometheus scrapes the controller again
        restore_scrape()
    run.restored = time.monotonic() - start
    if run.fired is not None:
        run.resolved = wait_for(lambda: not alert_active(), RESOLVE_WITHIN, start)
    return run


def _stop(signum: int, frame: object) -> None:
    raise SystemExit(143)  # runs the finally above: the policy goes, the scrape is back


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)  # PID 1 ignores SIGTERM unless it handles it
    deadline = time.monotonic() + REACH_WITHIN
    problem = unreachable(deadline)
    if problem is not None:
        print(f"not starting: {problem}")
        return 1
    while True:  # a connect isn't an answer: the first request can still be refused (PT-346)
        try:
            left = policy_age()
            break
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as e:
            if time.monotonic() >= deadline:
                host = urllib.parse.urlsplit(API).hostname
                print(f"not starting: {host}:443 still unreachable after {REACH_WITHIN}s: {e}")
                return 1
            time.sleep(2)
    if left is not None and left < STALE_AFTER:
        print(
            f"not starting: NetworkPolicy {NAMESPACE}/{POLICY} is {left:.0f}s old: a drill may run"
        )
        return 1
    if left is not None:
        print(f"removing NetworkPolicy {NAMESPACE}/{POLICY}, left {left:.0f}s ago by a dead drill")
        restore_scrape()
        if wait_for(lambda: not alert_active(), RESOLVE_WITHIN, time.monotonic()) is None:
            print(f"not starting: {ALERT} didn't resolve within {RESOLVE_WITHIN}s of the removal")
            return 1
    settle = time.monotonic() + SETTLE_WITHIN
    waiting = False
    while (problem := unsettled()) is not None:
        if time.monotonic() >= settle:
            print(f"not starting: {problem} after {SETTLE_WITHIN}s")
            return 1
        if not waiting:
            print(f"waiting up to {SETTLE_WITHIN}s: {problem}", flush=True)
            waiting = True
        time.sleep(5)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"drill: {started}, killing {NAMESPACE}/{DEPLOYMENT}'s pod, scrape cut", flush=True)
    run = drill()
    print(report(run))
    problems = verdict(run)
    for problem in problems:
        print(f"FAIL: {problem}")
    print("PASS" if not problems else "FAIL")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
