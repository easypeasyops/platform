"""scripts/oncall-check.py (PT-227): Claude starts only for a new problem that has lasted the
settle time since the last wake, once, one at a time. A fake clock and recorded /api/problems
entries (PT-226, tools/servicemonitor/README.md); nothing reaches a cluster, Docker or a model.
"""

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("oncall_check", ROOT / "scripts/oncall-check.py")
assert _spec
assert _spec.loader
oncall = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oncall)

T0 = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)
WAKE = T0 - timedelta(hours=2)
MIN = timedelta(minutes=1)

ALERT = {
    "id": "3f0c9a1e5b7d2c48", "kind": "alert", "namespace": "shortly-staging",
    "name": "SLOErrorBudgetBurn",
    "severity": "critical", "since": "2026-12-11T17:58:00+00:00", "runbook": "slo-alerts",
}  # fmt: skip
CRONJOB = {
    "id": "8b21d07c4e9fa365", "kind": "CronJob", "namespace": "aipostit-prod", "name": "purge",
    "severity": "warning", "since": "2026-12-11T17:59:00+00:00", "runbook": None,
}  # fmt: skip


class Laptop:
    """The check's world: a clock, the last wake, what servicemonitor says, the runs started."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(oncall, "STATE", tmp_path)
        monkeypatch.setattr(oncall, "WATCHDOG", tmp_path / "no-watchdog")
        self.state = tmp_path
        self.at = T0
        self.wake: datetime | None = WAKE
        self.node: datetime | None = WAKE - timedelta(days=1)
        self.problems: list[dict[str, Any]] = []
        self.started: list[str] = []

    def check(self, dry_run: bool = False) -> str:
        def start(problem: dict[str, Any], at: datetime, dry: bool) -> str:
            self.started.append(problem["id"])
            return "ok"

        return str(
            oncall.check(
                self.at,
                dry_run=dry_run,
                wake=lambda: self.wake,
                node=lambda: self.node,
                problems=lambda: list(self.problems),
                start=start,
            )
        )

    def every_5_minutes(self, minutes: int) -> None:
        for _ in range(minutes // 5):
            self.at += 5 * MIN
            self.check()


@pytest.fixture
def laptop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Laptop:
    return Laptop(tmp_path, monkeypatch)


def test_nothing_wrong_starts_nothing(laptop: Laptop) -> None:
    laptop.check()
    laptop.every_5_minutes(60)
    assert laptop.started == []


def test_a_new_problem_waits_the_settle_time_then_starts_one_run(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    assert "settles" in laptop.check()
    laptop.every_5_minutes(10)
    assert laptop.started == []
    laptop.every_5_minutes(5)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_a_known_problem_starts_no_second_run(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(15)
    laptop.every_5_minutes(120)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_a_resolved_problem_is_forgotten_and_is_new_if_it_comes_back(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(15)
    laptop.problems = []
    laptop.every_5_minutes(5)
    assert '"3f0c9a1e5b7d2c48"' not in (laptop.state / "state.json").read_text()
    laptop.problems = [ALERT]
    laptop.every_5_minutes(15)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    laptop.every_5_minutes(5)
    assert laptop.started == ["3f0c9a1e5b7d2c48", "3f0c9a1e5b7d2c48"]


def test_a_problem_gone_inside_the_settle_time_starts_nothing(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(10)
    laptop.problems = []
    laptop.every_5_minutes(60)
    assert laptop.started == []


def test_a_wake_restarts_the_settle_time(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(10)
    laptop.wake = laptop.at  # the laptop slept and woke: rule groups and pods catch up
    laptop.every_5_minutes(10)
    assert laptop.started == []
    laptop.every_5_minutes(5)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_wake_noise_that_clears_within_the_settle_time_starts_nothing(laptop: Laptop) -> None:
    laptop.wake = laptop.at
    laptop.problems = [ALERT, CRONJOB]  # restarts and a late CronJob, right after a wake
    laptop.check()
    laptop.every_5_minutes(10)
    laptop.problems = []
    laptop.every_5_minutes(60)
    assert laptop.started == []


def test_a_new_node_counts_as_a_wake(laptop: Laptop) -> None:
    laptop.node = laptop.at  # cluster.sh up: everything starts at once
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(10)
    assert laptop.started == []


def test_one_problem_at_a_time_the_oldest_first(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(5)
    laptop.problems = [CRONJOB, ALERT]
    laptop.every_5_minutes(10)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    assert "8b21d07c4e9fa365 settles" in laptop.check()
    laptop.every_5_minutes(10)
    assert laptop.started == ["3f0c9a1e5b7d2c48", "8b21d07c4e9fa365"]


def test_servicemonitor_unreachable_is_a_problem(
    laptop: Laptop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oncall, "PROBLEMS_URL", "http://127.0.0.1:9/api/problems")
    (problem,) = oncall.fetch_problems()
    assert problem["id"] == "servicemonitor-unreachable"
    assert "127.0.0.1:9" in problem["detail"]


def test_no_cluster_skips_without_forgetting(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.node = None  # cluster.sh down
    assert "skipped" in laptop.check()
    laptop.node = WAKE
    laptop.every_5_minutes(15)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_paused_starts_nothing_and_acts_once_unpaused(laptop: Laptop) -> None:
    (laptop.state / "paused").touch()
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(15)
    assert "paused: would start for 3f0c9a1e5b7d2c48" in laptop.check()
    assert laptop.started == []
    (laptop.state / "paused").unlink()
    laptop.every_5_minutes(5)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_a_dry_run_writes_nothing(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check(dry_run=True)
    assert not (laptop.state / "state.json").exists()


def test_the_watchdog_state_is_a_problem_once_its_file_exists(tmp_path: Path) -> None:
    state = tmp_path / "watchdog.json"

    def write(alarm: bool, checked: datetime) -> None:
        state.write_text(json.dumps({"last_ping": "2026-12-11T17:55:00+00:00", "alarm": alarm,
                                     "checked": checked.isoformat()}))  # fmt: skip

    assert oncall.watchdog_problems(T0, state) == []
    write(alarm=False, checked=T0 - MIN)
    assert oncall.watchdog_problems(T0, state) == []
    write(alarm=True, checked=T0 - MIN)
    (problem,) = oncall.watchdog_problems(T0, state)
    assert problem["id"] == "alerting-not-alive"
    write(alarm=False, checked=T0 - 6 * MIN)
    (problem,) = oncall.watchdog_problems(T0, state)
    assert problem["id"] == "watchdog-receiver-stopped"
    state.write_text("not json")
    (problem,) = oncall.watchdog_problems(T0, state)
    assert problem["id"] == "watchdog-unreadable"


def test_the_prompt_names_the_allowlist() -> None:
    text = oncall.prompt(ALERT)
    assert "The allowlist exists: scripts/oncall/allowlist.yaml. Follow it." in text
    assert "no spare memory" in text
    assert '"runbook": "slo-alerts"' in text


def test_the_prompt_falls_back_to_diagnose_and_ticket_without_the_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "brief.md").write_text((oncall.ONCALL / "brief.md").read_text())
    monkeypatch.setattr(oncall, "ONCALL", tmp_path)
    text = oncall.prompt(ALERT)
    assert "no allowlist yet: diagnose read only and file or update a PT ticket" in text
    assert "no spare memory" in text
    assert '"runbook": "slo-alerts"' in text


def test_the_command_is_headless_with_the_fixed_tool_list() -> None:
    command = oncall.claude_command()
    assert command[:2] == ["claude", "-p"]
    assert command[command.index("--agent") + 1] == "platform-devops-engineer"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--permission-prompts") + 1] == "none"
    assert command[command.index("--setting-sources") + 1] == "project"
    allowed = command[command.index("--allowedTools") + 1].split(",")
    assert allowed == oncall.allowed_tools()
    assert not any(t.startswith(("Edit", "Write", "Bash(git", "Bash(gh")) for t in allowed)


@pytest.mark.skipif(sys.platform != "darwin", reason="kern.waketime is macOS's")
def test_the_wake_time_reads_without_launchds_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # launchd's default: no /usr/sbin
    assert oncall.mac_wake() is not None


def test_a_servicemonitor_restart_doesnt_make_a_handled_problem_new(laptop: Laptop) -> None:
    laptop.problems = [ALERT]
    laptop.check()
    laptop.every_5_minutes(15)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    laptop.problems = [oncall.monitor_problem(oncall.MONITOR_DEGRADED, "503")]  # restarting
    laptop.every_5_minutes(5)
    laptop.problems = [ALERT]  # back, same id, a new `since`
    laptop.every_5_minutes(60)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_a_503_is_servicemonitor_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"error": "a source did not answer: alerts", "sources": {}}'

    def answer_503(url: str, timeout: int) -> None:
        raise oncall.urllib.error.HTTPError(
            url, 503, "Service Unavailable", Message(), BytesIO(body)
        )

    monkeypatch.setattr(oncall.urllib.request, "urlopen", answer_503)
    (problem,) = oncall.fetch_problems()
    assert problem["id"] == "servicemonitor-degraded"
    assert "a source did not answer: alerts" in problem["detail"]
