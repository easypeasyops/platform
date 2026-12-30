"""The service chart's canary analysis (templates/analysistemplate.yaml) outlasts a restart of
Prometheus, and still aborts a bad release at once (PT-414)."""

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
ANALYSIS = yaml.safe_load((ROOT / "charts/service/values.yaml").read_text())["canary"]["analysis"]
RETRY = 10  # seconds: Argo Rollouts retries a measurement that errored this often


def _seconds(value: str) -> int:
    match = re.fullmatch(r"(\d+)s", value)
    assert match, value
    return int(match[1])


def _metrics() -> dict[str, dict[str, Any]]:
    docs = yaml.safe_load_all((ROOT / "charts/service/tests/shortly/prod.golden.yaml").read_text())
    (template,) = [d for d in docs if d and d["kind"] == "AnalysisTemplate"]
    return {m["name"]: m for m in template["spec"]["metrics"]}


def test_the_checks_and_their_traffic_outlast_a_restart_of_prometheus() -> None:
    """GKE run 52505450825: the upgrade restarted Prometheus, five failed queries in a row
    aborted shortly-prod's canary, and nothing retries an aborted one. An error doesn't use up
    a check's `count`, so the checks end later by the outage: the k6 traffic must last too."""
    metrics = _metrics()
    outage = ANALYSIS["count"] * _seconds(ANALYSIS["interval"])
    assert outage >= 120
    checks = {n: m for n, m in metrics.items() if n != "synthetic-traffic"}
    assert {"traffic", "error-ratio"} <= set(checks)
    for name, metric in checks.items():
        assert metric.get("consecutiveErrorLimit", 4) * RETRY >= outage, name

    job = metrics["synthetic-traffic"]["provider"]["job"]["spec"]
    (container,) = job["template"]["spec"]["containers"]
    (duration,) = [e["value"] for e in container["env"] if e["name"] == "DURATION"]
    last_check = _seconds(ANALYSIS["initialDelay"]) + outage - _seconds(ANALYSIS["interval"])
    assert _seconds(duration) >= last_check + outage


def test_a_prometheus_that_has_just_restarted_does_not_read_as_no_traffic() -> None:
    """`traffic` answers 0 only once a canary pod was scraped twice in the window; before that
    it has no result, which Argo Rollouts retries, where a 0 would be a failed measurement."""
    query = _metrics()["traffic"]["provider"]["prometheus"]["query"]
    rate, scraped = query.split("and on()")
    assert "or vector(0)" in rate
    selector = r'namespace="shortly-prod", rollouts_pod_template_hash="{{args.canary-hash}}"'
    assert scraped.strip() == f"(max(count_over_time(up{{{selector}}}[1m])) >= 2)"


def test_a_canary_that_answers_5xx_is_aborted_by_its_first_bad_measurement() -> None:
    """Only a query that gets no answer is retried. A bad answer is a failure, not an error."""
    error_ratio = _metrics()["error-ratio"]
    assert error_ratio["failureLimit"] == 0
    assert error_ratio["successCondition"] == f"result[0] <= {ANALYSIS['maxErrorRatio']}"
    assert error_ratio["initialDelay"] == ANALYSIS["initialDelay"]
