"""scripts/alerts-firing.sh: which alerts are firing now? The incident skills run it to prove
a fix (PT-313). Runs against a stub kubectl that prints a canned Alertmanager v2 alert list
and records its arguments, so nothing touches a cluster.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/alerts-firing.sh"


def _alert(
    name: str, starts: str, namespace: str | None = None, severity: str | None = None
) -> dict[str, Any]:
    labels = {"alertname": name}
    if namespace:
        labels["namespace"] = namespace
    if severity:
        labels["severity"] = severity
    return {"labels": labels, "startsAt": starts, "status": {"state": "active"}}


WATCHDOG = _alert("Watchdog", "2026-12-16T19:01:39.547Z", severity="none")
OLD = _alert("PodCrashLooping", "2026-12-10T08:00:00.123Z", "shortly", "warning")
NEW = _alert("HighLatency", "2026-12-15T08:00:00.000Z", "monitoring", "critical")


def _run(
    tmp_path: Path, alerts: list[dict[str, Any]], *args: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(f'#!/usr/bin/env bash\necho "$*" >> {calls}\nprintf %s "$FAKE_ALERTS"\n')
    kubectl.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k != "KUBE_CONTEXT"}
    full_env = {
        **base,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_ALERTS": json.dumps(alerts),
        **env,
    }
    result = subprocess.run([str(SCRIPT), *args], capture_output=True, text=True, env=full_env)
    return result, calls.read_text() if calls.exists() else ""


def test_watchdog_has_no_namespace_and_since_is_utc_to_the_second(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, [WATCHDOG])
    assert result.returncode == 0, result.stderr
    header, row = result.stdout.splitlines()
    assert header.split() == ["ALERT", "NAMESPACE", "SEVERITY", "SINCE"]
    assert row.split()[:4] == ["Watchdog", "-", "none", "2026-12-16T19:01:39Z"]
    assert "ago)" in row


def test_oldest_first(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, [WATCHDOG, NEW, OLD])
    names = [line.split()[0] for line in result.stdout.splitlines()[1:]]
    assert names == ["PodCrashLooping", "HighLatency", "Watchdog"]


def test_a_namespace_keeps_only_its_alerts_and_drops_watchdog(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, [WATCHDOG, NEW, OLD], "shortly")
    assert "PodCrashLooping" in result.stdout
    assert "HighLatency" not in result.stdout
    assert "Watchdog" not in result.stdout


def test_nothing_firing_says_so_and_exits_zero(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, [])
    assert (result.returncode, result.stdout.strip()) == (0, "no alerts firing")


def test_nothing_firing_in_a_namespace_names_it(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, [WATCHDOG], "shortly")
    assert (result.returncode, result.stdout.strip()) == (0, "no alerts firing in shortly")


def test_asks_alertmanager_through_the_proxy_on_the_default_context(tmp_path: Path) -> None:
    _, calls = _run(tmp_path, [])
    assert "--context kind-shortly" in calls
    assert "services/http:kps-alertmanager:9093/proxy/api/v2/alerts" in calls
    assert "active=true&silenced=false" in calls


def test_kube_context_overrides_the_cluster(tmp_path: Path) -> None:
    _, calls = _run(tmp_path, [], KUBE_CONTEXT="kind-other")
    assert "--context kind-other" in calls
    assert "kind-shortly" not in calls
