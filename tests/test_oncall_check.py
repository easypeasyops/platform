"""scripts/oncall-check.py (PT-227): Claude starts only for a new problem that has lasted the
settle time since the last wake, once, one at a time. Its brakes (PT-229): a pause, a PR limit,
and a revert of its own fix that didn't clear the problem. A fake clock, recorded /api/problems
entries (PT-226, tools/servicemonitor/README.md) and a fake GitHub; nothing reaches a cluster,
GitHub, Slack, Docker or a model.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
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
FIX_ALERT = {  # PT-323: an alert the allowlist lets a run fix alone (alone, alone_if matches)
    "id": "3f0c9a1e5b7d2c48", "kind": "alert", "namespace": None, "name": "ArgoCDSyncFailed",
    "application": "shortly-staging",
    "labels": {"alertname": "ArgoCDSyncFailed", "name": "shortly-staging", "project": "apps"},
    "severity": "critical", "since": "2026-12-11T17:58:00+00:00", "runbook": "argocd",
}  # fmt: skip
ARGO_ALERT = {
    "id": "a7d4e1c20b958f36", "kind": "alert", "namespace": None, "name": "ArgoCDSyncFailed",
    "labels": {"alertname": "ArgoCDSyncFailed", "name": "platform-staging"},
    "severity": "critical", "since": "2026-12-11T17:58:00+00:00", "runbook": "argocd",
}  # fmt: skip
CRONJOB_ALERT = {
    "id": "c5e8f1a2d4b60973", "kind": "alert", "namespace": "shortly-prod",
    "name": "CronJobRunMissed",
    "severity": "ticket", "since": "2026-12-11T17:58:00+00:00",
    "runbook": "app-cronjob-and-job-alerts",
}  # fmt: skip
CRONJOB = {
    "id": "8b21d07c4e9fa365", "kind": "CronJob", "namespace": "aipostit-prod", "name": "purge",
    "severity": "warning", "since": "2026-12-11T17:59:00+00:00", "runbook": None,
}  # fmt: skip


class FakeGitHub:
    """The agent's PRs as `gh` would list them, and what the check did to them."""

    def __init__(self) -> None:
        self.prs: list[dict[str, Any]] = []
        self.auto_merged: list[int] = []
        self.disabled: list[int] = []  # PT-324: each try to turn a PR's auto-merge off
        self.disable_error = ""  # gh's stderr when turning it off fails
        self.reverted: list[int] = []
        self.closed: list[str] = []

    def open_pr(
        self, at: datetime, files: list[str] | None = None, title: str = "oncall: PT-251: x"
    ) -> dict[str, Any]:
        n = 900 + len(self.prs)
        pr = {"number": n, "id": f"PR_{n}", "url": f"https://github.com/x/pull/{n}",
              "title": title, "state": "OPEN", "created": at.isoformat(), "merged": None,
              "auto_merge": False, "files": files or ["deploy/kind/gateway/x.yaml"]}  # fmt: skip
        self.prs.append(pr)
        return pr

    def merge(self, pr: dict[str, Any], at: datetime) -> None:
        pr.update(state="MERGED", merged=at.isoformat(), files=[])

    def agent_prs(self) -> list[dict[str, Any]]:
        return [dict(pr) for pr in self.prs]

    def auto_merge(self, pr: dict[str, Any]) -> None:
        self.auto_merged.append(pr["number"])
        next(p for p in self.prs if p["number"] == pr["number"])["auto_merge"] = True

    def disable_auto_merge(self, pr: dict[str, Any]) -> None:
        self.disabled.append(pr["number"])
        if self.disable_error:
            raise subprocess.CalledProcessError(1, "gh", stderr=self.disable_error)
        next(p for p in self.prs if p["number"] == pr["number"])["auto_merge"] = False

    def revert(self, pr: dict[str, Any], why: str) -> str:
        self.reverted.append(pr["number"])
        return f"https://github.com/x/pull/{pr['number']}-revert"

    def close_issue(self, url: str, comment: str) -> None:
        self.closed.append(url)


class Laptop:
    """The check's world: a clock, the last wake, what servicemonitor says, the runs started."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(oncall, "STATE", tmp_path)
        monkeypatch.setattr(oncall, "WATCHDOG", tmp_path / "no-watchdog")
        self.posts: list[str] = []
        monkeypatch.setattr(oncall, "post_to_slack", self.post)
        self.state = tmp_path
        self.at = T0
        self.wake: datetime | None = WAKE
        self.node: datetime | None = WAKE - timedelta(days=1)
        self.problems: list[dict[str, Any]] = []
        self.started: list[str] = []
        self.modes: list[str | None] = []  # None: the run may fix alone; else why only a ticket
        self.github = FakeGitHub()
        self.fix: list[str] | None = None  # a run that may fix alone opens a PR changing these
        self.rogue = False  # PT-323: a ticket-only run opens its PR anyway
        self.answer = ""  # what each run answers
        self.tickets: list[tuple[str, str]] = []  # PT-252: (key, comment) of each ticket closed
        self.jira_fails = False

    def close_ticket(self, key: str, comment: str) -> None:
        if self.jira_fails:
            raise RuntimeError("failed: transitionJiraIssue answered 503")
        self.tickets.append((key, comment))

    def post(self, text: str) -> str:
        self.posts.append(text)
        return "posted"

    def check(self, dry_run: bool = False) -> str:
        def start(
            problem: dict[str, Any], at: datetime, dry: bool, only: str | None
        ) -> tuple[str, str]:
            self.started.append(problem["id"])
            self.modes.append(only)
            if (only is None or self.rogue) and self.fix is not None:
                self.github.open_pr(at, self.fix)
            return "ok", self.answer

        return str(
            oncall.check(
                self.at,
                dry_run=dry_run,
                wake=lambda: self.wake,
                node=lambda: self.node,
                problems=lambda: list(self.problems),
                start=start,
                hub=self.github,
                close=self.close_ticket,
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


def test_an_alert_with_its_own_settle_time_starts_after_it_the_others_after_15(
    laptop: Laptop,
) -> None:
    """PT-243: ArgoCDSyncFailed has `settle: 5` in the allowlist; it clears in about 15 minutes."""
    laptop.problems = [ALERT, ARGO_ALERT]
    laptop.check()
    assert laptop.started == []
    laptop.every_5_minutes(5)
    assert laptop.started == ["a7d4e1c20b958f36"]
    laptop.every_5_minutes(5)
    assert laptop.started == ["a7d4e1c20b958f36"]
    laptop.every_5_minutes(5)
    assert laptop.started == ["a7d4e1c20b958f36", "3f0c9a1e5b7d2c48"]


def test_a_wake_restarts_the_own_settle_time_of_an_alert(laptop: Laptop) -> None:
    laptop.problems = [ARGO_ALERT]
    laptop.check()
    laptop.at += 4 * MIN
    laptop.wake = laptop.at
    laptop.check()
    laptop.at += 4 * MIN  # 8 minutes since first seen, 4 since the wake
    laptop.check()
    assert laptop.started == []
    laptop.at += 1 * MIN  # 5 since the wake
    laptop.check()
    assert laptop.started == ["a7d4e1c20b958f36"]


def test_a_cronjob_problem_after_a_wake_waits_2_hours_the_others_15(laptop: Laptop) -> None:
    """PT-264: an hourly CronJob that missed runs while the laptop slept clears only at its
    next run, an hour or two after the wake; 15 minutes filed four tickets on 2026-12-13."""
    laptop.wake = laptop.at
    laptop.problems = [ALERT, CRONJOB_ALERT, CRONJOB]
    laptop.check()
    laptop.every_5_minutes(15)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    laptop.every_5_minutes(100)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    assert "c5e8f1a2d4b60973 settles" in laptop.check()
    laptop.every_5_minutes(5)  # 120 minutes since the wake
    assert laptop.started == ["3f0c9a1e5b7d2c48", "c5e8f1a2d4b60973"]
    laptop.every_5_minutes(5)
    assert laptop.started == ["3f0c9a1e5b7d2c48", "c5e8f1a2d4b60973", "8b21d07c4e9fa365"]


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
    laptop.problems = [{**CRONJOB, "kind": "Deployment"}, ALERT]  # a CronJob waits 2 hours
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
    text = oncall.prompt(FIX_ALERT)
    assert "The allowlist exists: scripts/oncall/allowlist.yaml. Follow it." in text
    assert "no spare memory" in text
    assert '"runbook": "argocd"' in text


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
    assert not any(t.startswith(("Edit", "Write", "Bash(gh")) for t in allowed)
    git = {t for t in allowed if t.startswith("Bash(git")}
    assert git == {"Bash(git log *)", "Bash(git show *)"}


def test_every_run_can_read_the_git_history_and_only_an_app_run_edits_a_ticket() -> None:
    edit = "mcp__claude_ai_Atlassian_MCP__editJiraIssue"
    for alone, repo in [(False, None), (True, None), (False, LINKS), (True, LINKS)]:
        tools = oncall.allowed_tools(alone, repo)
        assert "Bash(git log *)" in tools, (alone, repo)
        assert "Bash(git show *)" in tools, (alone, repo)
        assert (edit in tools) == bool(repo), (alone, repo)  # it links the app issue


def test_the_git_log_rule_matches_output_so_the_guard_is_what_stops_it() -> None:
    rules = oncall.allowed_tools()
    command = "git log --output=apps/shortly/envs/prod.yaml"
    assert _allows(rules, command)  # the prefix rule can't tell; gh-issue-guard.py refuses it


@pytest.mark.skipif(sys.platform != "darwin", reason="kern.waketime is macOS's")
def test_the_wake_time_reads_without_launchds_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # launchd's default: no /usr/sbin
    assert oncall.mac_wake() is not None


def test_a_boot_counts_as_a_wake(monkeypatch: pytest.MonkeyPatch) -> None:
    def sysctl(out: str) -> None:
        done = subprocess.CompletedProcess([], 0, stdout=out, stderr="")
        monkeypatch.setattr(oncall.subprocess, "run", lambda *a, **k: done)

    boot = "{ sec = 1797117915, usec = 900794 } Sat Dec 12 15:25:15 2026\n"
    sysctl("{ sec = 0, usec = 0 } Wed Dec 31 16:00:00 1969\n" + boot)  # no sleep since boot
    assert oncall.mac_wake() == datetime.fromtimestamp(1797117915, UTC)
    sysctl("{ sec = 1797200000, usec = 1 } Sun Dec 13 14:13:20 2026\n" + boot)  # slept since
    assert oncall.mac_wake() == datetime.fromtimestamp(1797200000, UTC)
    sysctl("")
    assert oncall.mac_wake() is None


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


# --- PT-230: the run's ticket, Slack post and PR prefix --------------------------------------

ANSWER = """Diagnosed shortly-staging's burn: the last release.
problem: 3f0c9a1e5b7d2c48
ticket: PT-301 filed
pr: https://github.com/easypeasyops/platform/pull/801
class: alone"""
FAKE_TOKEN = "xoxb-fake"  # noqa: S105 (not a token)


def test_the_brief_files_one_incident_with_five_parts_and_a_pr_prefix() -> None:
    brief = (ROOT / "scripts/oncall/brief.md").read_text()
    for part in ["What /api/problems said", "Evidence", "Action class", "PR", "Result"]:
        assert f"**{part}:**" in brief
    assert "labels = {label} AND statusCategory != Done" in brief  # one per alert (PT-384)
    assert "type Bug" in brief
    assert 'assignToSprint: "active"' in brief
    assert "branch starts `oncall/`" in brief
    assert "title `oncall: `" in brief


def test_the_brief_titles_the_ticket_by_where_not_namespace() -> None:
    brief = (ROOT / "scripts/oncall/brief.md").read_text()
    assert "summary `<name> in <where>: <what is wrong>`" in brief
    assert "in <namespace>" not in brief  # an Argo CD alert has no namespace: "in None"


def test_the_prompt_tells_the_run_whether_slack_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SLACK", raising=False)
    assert "Slack is on" in oncall.prompt(ALERT)
    monkeypatch.setenv("SLACK", "0")
    assert '"Slack: skipped (SLACK=0)"' in oncall.prompt(ALERT)


def test_the_run_answer_is_read_from_claudes_json(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    out.write_text("a warning on stderr\n" + oncall.json.dumps({"result": ANSWER}) + "\n")
    assert oncall.run_answer(out) == ANSWER
    out.write_text("killed before it answered\n")
    assert oncall.run_answer(out) == ""


def test_the_slack_post_is_links_only() -> None:
    text = oncall.slack_text(ALERT, ANSWER)
    assert text == (
        "On-call agent: SLOErrorBudgetBurn in shortly-staging: filed"
        f" {oncall.JIRA_BROWSE}PT-301"
        ", PR https://github.com/easypeasyops/platform/pull/801, class alone"
    )
    assert "release" not in text  # the answer's prose stays out
    no_ticket = oncall.slack_text(ALERT, "it crashed")
    assert "no ticket" in no_ticket
    assert "3f0c9a1e5b7d2c48" in no_ticket
    pasted = ANSWER.replace("pull/801", "pull/801 and the token xoxb-1")
    assert "PR none" in oncall.slack_text(ALERT, pasted)


def test_the_slack_post_leaves_out_a_missing_namespace() -> None:
    """PT-242: an Argo CD alert has `"namespace": None`; the post never says "in None"."""
    argo = {**ALERT, "namespace": None, "name": "ArgoCDAppUnhealthy"}
    no_namespace = {k: v for k, v in argo.items() if k != "namespace"}
    for problem in (argo, no_namespace):
        ticketed = oncall.slack_text(problem, ANSWER)
        assert ticketed.startswith(
            f"On-call agent: ArgoCDAppUnhealthy: filed {oncall.JIRA_BROWSE}PT-301,"
        )
        no_ticket = oncall.slack_text(problem, "it crashed")
        assert no_ticket.startswith(
            "On-call agent: ArgoCDAppUnhealthy (3f0c9a1e5b7d2c48): no ticket;"
        )
        for text in (ticketed, no_ticket):
            assert "in None" not in text


def test_the_slack_post_names_an_argo_alerts_application() -> None:
    """PT-244: no namespace, so the post says the Application /api/problems gives (PT-242)."""
    argo = {**ALERT, "namespace": None, "name": "ArgoCDAppUnhealthy"}
    argo["application"] = "oncall-drill-staging"
    assert oncall.slack_text(argo, ANSWER).startswith(
        "On-call agent: ArgoCDAppUnhealthy in oncall-drill-staging: filed"
    )
    assert oncall.slack_text(argo, "it crashed").startswith(
        "On-call agent: ArgoCDAppUnhealthy in oncall-drill-staging (3f0c9a1e5b7d2c48): no ticket;"
    )
    in_namespace = oncall.slack_text({**argo, "namespace": "shortly-staging"}, ANSWER)
    assert in_namespace.startswith("On-call agent: ArgoCDAppUnhealthy in shortly-staging:")


def test_the_agent_kubeconfig_is_rewritten_before_a_run(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 1 if len(calls) > 1 else 0, "", "no cluster")

    monkeypatch.setattr(oncall.subprocess, "run", run)
    assert oncall.refresh_kubeconfig() == ""
    assert calls == [[str(ROOT / "scripts/agent-kubeconfig.sh")]]
    assert "not refreshed: no cluster" in oncall.refresh_kubeconfig()


def test_a_run_gets_the_platforms_repo_for_its_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """gh-issue-guard.py allows the alone revert's PR only to ONCALL_PLATFORM_REPO (PT-279)."""
    envs: list[dict[str, str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        envs.append(kwargs["env"])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(oncall, "STATE", tmp_path)
    monkeypatch.setattr(oncall, "refresh_kubeconfig", lambda: "")
    monkeypatch.setattr(oncall, "post_to_slack", lambda text: "not posted")
    monkeypatch.setattr(oncall.subprocess, "run", run)
    problem = {"id": "abc", "kind": "alert", "name": "X"}
    oncall.run_claude(problem, datetime.now(UTC), dry_run=False, only_ticket=None)
    assert envs[0]["ONCALL_PLATFORM_REPO"] == oncall.REPO
    assert "{org}/{repo}".format(**oncall.PLATFORM["github"]) == oncall.REPO


def test_slack_off_posts_nothing_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLACK", "0")
    monkeypatch.setattr(oncall.subprocess, "run", lambda *a, **k: pytest.fail("ran"))
    assert oncall.post_to_slack("x") == "Slack skipped (SLACK=0)"
    assert "<key>SLACK</key><string>0</string>" in oncall.plist()


def test_slack_gets_the_token_in_its_environment_never_an_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SLACK", raising=False)
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    class Done:
        returncode, stdout, stderr = 0, "posted to #platform-alerts\n", ""

    def run(command: list[str], **kwargs: Any) -> Done:
        calls.append((command, kwargs.get("env")))
        Done.stdout = f"{FAKE_TOKEN}\n" if command[0] == "security" else Done.stdout
        return Done()

    monkeypatch.setattr(oncall.subprocess, "run", run)
    oncall.post_to_slack("hello")
    (_, _), (command, env) = calls
    assert command == [str(ROOT / "scripts/ci-slack.sh"), "hello"]
    assert env
    assert env["SLACK_BOT_TOKEN"] == FAKE_TOKEN
    assert "<key>SLACK</key>" not in oncall.plist()


def test_servicemonitor_marks_the_prefix_the_brief_gives() -> None:
    """tools/servicemonitor/app/history.py rings the hours of merges whose title starts with
    its AGENT_PREFIX (PT-230): the brief must tell the agent the same one."""
    history = (ROOT / "tools/servicemonitor/app/history.py").read_text()
    prefix = re.search(r'^AGENT_PREFIX = "(.+)"$', history, re.M)
    assert prefix
    assert f"its title `{prefix[1]}`" in (ROOT / "scripts/oncall/brief.md").read_text()


# --- brakes (PT-229) --------------------------------------------------------------------------


def settle(laptop: Laptop, problem: dict[str, Any]) -> None:
    """The problem appears and lasts the settle time: the check starts a run for it."""
    laptop.problems = [problem]
    laptop.check()
    laptop.every_5_minutes(15)


def test_pause_and_unpause_are_one_command_each(
    laptop: Laptop, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(oncall, "now", lambda: T0)
    monkeypatch.setattr(sys, "argv", ["oncall-check.py", "pause", "drill", "PT-232"])
    oncall.main()
    assert "drill PT-232" in (laptop.state / "paused").read_text()
    settle(laptop, ALERT)
    assert laptop.started == []
    assert '"3f0c9a1e5b7d2c48"' in (laptop.state / "state.json").read_text()  # still recorded
    monkeypatch.setattr(sys, "argv", ["oncall-check.py", "unpause"])
    oncall.main()
    assert "unpaused" in capsys.readouterr().out
    laptop.every_5_minutes(5)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]


def test_a_run_may_fix_alone_under_the_limit(laptop: Laptop) -> None:
    settle(laptop, FIX_ALERT)
    assert laptop.modes == [None]


def own_pr(laptop: Laptop, at: datetime) -> dict[str, Any]:
    """An open agent PR a run for FIX_ALERT opened earlier: tied to it, its writes recorded."""
    pr = laptop.github.open_pr(at)
    path = laptop.state / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    state.setdefault("pr_problems", {})[str(pr["number"])] = FIX_ALERT["id"]
    state.setdefault("pr_writes", {})[str(pr["number"])] = ["*"]
    path.write_text(json.dumps(state))
    return pr


def old_fixes(laptop: Laptop, *hours_ago: int) -> None:
    """Agent PRs opened (and merged 10 minutes later) that many hours ago."""
    for hours in hours_ago:
        pr = laptop.github.open_pr(laptop.at - timedelta(hours=hours))
        laptop.github.merge(pr, laptop.at - timedelta(hours=hours) + 10 * MIN)


def a_fix_merged(laptop: Laptop) -> datetime:
    """A run for FIX_ALERT opens its fix; it merges 5 minutes later. Returns the merge time."""
    laptop.fix = ["deploy/kind/x.yaml"]
    settle(laptop, FIX_ALERT)
    (pr,) = laptop.github.prs
    laptop.at += 5 * MIN
    laptop.github.merge(pr, laptop.at)
    return laptop.at


def test_a_fourth_pr_in_a_day_is_a_ticket(laptop: Laptop) -> None:
    old_fixes(laptop, 20, 12, 2)  # three fixes in the last 24 hours
    settle(laptop, FIX_ALERT)
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    assert "3 PRs in 24 hours" in (laptop.modes[0] or "")
    laptop.problems = []
    laptop.every_5_minutes(5)
    laptop.at += timedelta(hours=4)  # the first of the three is now over 24 hours old
    settle(laptop, ARGO_ALERT)
    assert laptop.modes[1] is None


def test_one_agent_pr_open_at_a_time(laptop: Laptop) -> None:
    own_pr(laptop, laptop.at - timedelta(hours=1))
    settle(laptop, FIX_ALERT)
    assert "#900 is still open" in (laptop.modes[0] or "")


def test_the_check_turns_on_auto_merge_for_the_runs_clean_pr(laptop: Laptop) -> None:
    laptop.fix = ["deploy/kind/x.yaml"]
    settle(laptop, FIX_ALERT)
    assert laptop.github.auto_merged == [900]  # right after the run
    laptop.every_5_minutes(10)
    assert laptop.github.auto_merged == [900]
    assert not (laptop.state / "paused").exists()


@pytest.mark.parametrize(
    "path",
    [
        "apps/shortly/envs/prod.yaml",
        "deploy/policies/x.yaml",
        "deploy/argocd/platform-bootstrap.yaml",
        "deploy/argocd/root/values.yaml",
        "charts/service/values.yaml",
        ".github/workflows/reusable-build.yml",
    ],
)
def test_a_pr_that_changes_a_never_path_is_held_and_pauses(laptop: Laptop, path: str) -> None:
    laptop.fix = [path]
    settle(laptop, FIX_ALERT)
    laptop.every_5_minutes(10)
    assert laptop.github.auto_merged == []
    assert (laptop.state / "paused").exists()
    (post,) = laptop.posts
    assert path in post


def test_a_pr_that_changes_only_a_staging_yaml_still_auto_merges(laptop: Laptop) -> None:
    laptop.fix = ["apps/shortly/envs/staging.yaml"]
    settle(laptop, FIX_ALERT)
    laptop.every_5_minutes(10)
    assert laptop.github.auto_merged == [900]
    assert not (laptop.state / "paused").exists()


def test_a_pr_over_the_limit_is_held_and_pauses(laptop: Laptop) -> None:
    old_fixes(laptop, 6, 4, 2)
    laptop.github.open_pr(laptop.at)  # a fourth, opened anyway
    laptop.check()
    assert laptop.github.auto_merged == []
    assert (laptop.state / "paused").exists()
    assert "more than 3 agent PRs" in laptop.posts[0]


def held_with_auto_merge_on(laptop: Laptop, reason: str) -> int:
    """An open agent PR with auto-merge on that the next check holds, for each reason; its
    number (PT-324)."""
    if reason == "never":  # a commit after auto-merge went on changes a never path
        laptop.fix = ["deploy/kind/x.yaml"]
        settle(laptop, FIX_ALERT)
        (pr,) = laptop.github.prs
        assert pr["auto_merge"]
        pr["files"] = ["apps/shortly/envs/prod.yaml"]
    elif reason == "second":
        own_pr(laptop, laptop.at - timedelta(hours=1))["auto_merge"] = True
        pr = own_pr(laptop, laptop.at)
        pr["auto_merge"] = True
    else:
        old_fixes(laptop, 6, 4, 2)
        pr = laptop.github.open_pr(laptop.at)
        pr["auto_merge"] = True
    laptop.at += 5 * MIN
    return int(pr["number"])


@pytest.mark.parametrize("reason", ["never", "second", "limit"])
def test_a_held_pr_has_its_auto_merge_turned_off_before_the_pause(
    laptop: Laptop, reason: str
) -> None:
    n = held_with_auto_merge_on(laptop, reason)
    assert f"turned off auto-merge #{n}" in laptop.check()
    assert laptop.github.disabled == [n]
    assert (laptop.state / "paused").exists()
    held_for = {"never": "apps/shortly/envs/prod.yaml", "second": "a second agent PR open",
                "limit": "more than 3 agent PRs"}  # fmt: skip
    assert held_for[reason] in laptop.posts[-1]
    laptop.every_5_minutes(10)
    assert laptop.github.disabled == [n]  # off now: not tried again


@pytest.mark.parametrize("reason", ["never", "second", "limit"])
def test_a_dry_run_only_says_it_would_turn_a_held_prs_auto_merge_off(
    laptop: Laptop, reason: str
) -> None:
    n = held_with_auto_merge_on(laptop, reason)
    assert f"would turn off auto-merge #{n}" in laptop.check(dry_run=True)
    assert laptop.github.disabled == []


def test_a_held_pr_whose_auto_merge_wont_turn_off_says_so_and_is_tried_again(
    laptop: Laptop,
) -> None:
    n = held_with_auto_merge_on(laptop, "limit")
    laptop.github.disable_error = "HTTP 502"
    line = laptop.check()
    assert f"turning off auto-merge #{n} FAILED (HTTP 502)" in line
    (post,) = laptop.posts
    assert "auto-merge" in post
    assert "FAILED (HTTP 502)" in post
    laptop.every_5_minutes(5)
    assert laptop.github.disabled == [n, n]
    laptop.github.disable_error = ""
    laptop.every_5_minutes(5)
    assert laptop.github.disabled == [n, n, n]
    laptop.every_5_minutes(10)
    assert laptop.github.disabled == [n, n, n]  # off now


def test_a_fix_that_doesnt_clear_its_problem_is_reverted_and_pauses(laptop: Laptop) -> None:
    merged = a_fix_merged(laptop)
    laptop.every_5_minutes(10)
    assert laptop.github.reverted == []
    laptop.every_5_minutes(10)
    assert laptop.github.reverted == [900]
    assert laptop.at - merged <= 20 * MIN
    assert (laptop.state / "paused").exists()
    (post,) = laptop.posts
    assert "didn't clear 3f0c9a1e5b7d2c48" in post
    assert "pull/900-revert" in post
    assert "scripts/oncall-check.py unpause" in post
    laptop.every_5_minutes(30)
    assert laptop.github.reverted == [900]  # once


def test_a_revert_that_fails_still_pauses_and_says_so(laptop: Laptop) -> None:
    def fails(pr: dict[str, Any], why: str) -> str:
        raise oncall.subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")

    laptop.github.revert = fails  # type: ignore[method-assign]
    a_fix_merged(laptop)
    laptop.every_5_minutes(20)
    assert (laptop.state / "paused").exists()
    (post,) = laptop.posts
    assert "revert FAILED (HTTP 502): revert it by hand" in post


def test_a_fix_that_clears_its_problem_stays(laptop: Laptop) -> None:
    a_fix_merged(laptop)
    laptop.problems = []
    laptop.every_5_minutes(10)
    laptop.at += 5 * MIN
    assert "#900 cleared 3f0c9a1e5b7d2c48" in laptop.check()
    assert laptop.github.reverted == []
    assert not (laptop.state / "paused").exists()


def test_a_fix_that_clears_its_problem_closes_its_ticket_with_evidence_once(
    laptop: Laptop,
) -> None:
    """PT-252: the run ends before its PR merges, so the check closes the ticket."""
    merged = a_fix_merged(laptop)
    laptop.every_5_minutes(5)  # still listed 5 minutes after the merge
    last_listed = laptop.at
    laptop.problems = []
    laptop.every_5_minutes(5)
    assert laptop.tickets == []  # gone, but not yet FIX_CHECK after the merge
    laptop.at += 5 * MIN
    line = laptop.check()
    assert "#900 cleared 3f0c9a1e5b7d2c48" in line
    assert "closed PT-251" in line
    ((key, comment),) = laptop.tickets
    assert key == "PT-251"
    for part in ("https://github.com/x/pull/900", oncall.local(merged),
                 oncall.local(last_listed), oncall.local(laptop.at)):  # fmt: skip
        assert part in comment
    laptop.every_5_minutes(60)
    assert len(laptop.tickets) == 1


def test_a_jira_failure_leaves_the_fix_verified_and_says_the_ticket_is_open(
    laptop: Laptop,
) -> None:
    laptop.jira_fails = True
    a_fix_merged(laptop)
    laptop.problems = []
    laptop.every_5_minutes(10)
    laptop.at += 5 * MIN
    line = laptop.check()
    assert "#900 cleared" in line
    assert "PT-251 left open, closing it failed (failed: transitionJiraIssue answered 503)" in line
    state = json.loads((laptop.state / "state.json").read_text())
    assert 900 in state["verified_prs"]
    assert state["to_close"] == []  # not tried again
    laptop.jira_fails = False
    laptop.every_5_minutes(30)
    assert laptop.tickets == []
    assert laptop.github.reverted == []


def test_a_cleared_pr_whose_title_names_no_ticket_closes_nothing(laptop: Laptop) -> None:
    laptop.fix = ["deploy/kind/x.yaml"]
    settle(laptop, FIX_ALERT)
    (pr,) = laptop.github.prs
    pr["title"] = "oncall: the gateway's x"
    laptop.github.merge(pr, laptop.at)
    laptop.problems = []
    laptop.every_5_minutes(20)
    assert laptop.tickets == []


def test_closing_a_ticket_runs_claude_with_only_the_two_jira_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        out = json.dumps({"result": "Commented and moved it.\n`closed PT-251`"})
        return subprocess.CompletedProcess(command, 0, stdout=out, stderr="")

    monkeypatch.setattr(oncall.subprocess, "run", run)
    oncall.close_ticket("PT-251", "evidence")
    (command,) = calls
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--allowedTools") + 1].split(",") == list(oncall.JIRA_TOOLS)
    assert "evidence" in command[2]
    monkeypatch.setattr(oncall.subprocess, "run", lambda c, **k: subprocess.CompletedProcess(
        c, 0, stdout=json.dumps({"result": "failed: 404"}), stderr=""))  # fmt: skip
    with pytest.raises(RuntimeError, match="failed: 404"):
        oncall.close_ticket("PT-251", "evidence")


def test_a_reverted_fix_is_never_retried_for_that_problem(laptop: Laptop) -> None:
    a_fix_merged(laptop)
    laptop.every_5_minutes(20)
    assert laptop.github.reverted == [900]
    laptop.problems = []
    laptop.every_5_minutes(5)  # resolved: forgotten, but its revert is not
    (laptop.state / "paused").unlink()
    laptop.at += timedelta(days=2)
    settle(laptop, FIX_ALERT)
    assert laptop.started == ["3f0c9a1e5b7d2c48", "3f0c9a1e5b7d2c48"]
    assert "was reverted" in (laptop.modes[1] or "")


def test_a_pr_nobody_tied_to_a_problem_is_never_reverted(laptop: Laptop) -> None:
    pr = laptop.github.open_pr(laptop.at)  # opened outside a run (before PT-229, say)
    laptop.github.merge(pr, laptop.at)
    laptop.problems = [ALERT]
    laptop.every_5_minutes(30)
    assert laptop.github.reverted == []


def test_no_revert_while_servicemonitor_cant_be_read(laptop: Laptop) -> None:
    a_fix_merged(laptop)
    laptop.problems = [oncall.monitor_problem(oncall.MONITOR_UNREACHABLE, "down")]
    laptop.every_5_minutes(30)
    assert laptop.github.reverted == []


def test_github_unreadable_means_ticket_only(laptop: Laptop) -> None:
    def fails() -> list[dict[str, Any]]:
        raise OSError("offline")

    laptop.github.agent_prs = fails  # type: ignore[method-assign]
    settle(laptop, FIX_ALERT)
    assert "GitHub couldn't be read" in (laptop.modes[0] or "")


def broken_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PT-333: scripts/oncall/ with an allowlist.yaml that isn't YAML."""
    broken = tmp_path / "oncall-broken"
    broken.mkdir()
    (broken / "allowlist.yaml").write_text("alerts: [unclosed\n")
    monkeypatch.setattr(oncall, "ONCALL", broken)


def test_an_unparsable_allowlist_files_the_ticket_only_and_names_the_parse_error(
    laptop: Laptop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PT-333: the check used to raise yaml.YAMLError from settle() before deciding anything:
    no run, no ticket. Now the run is ticket-only and its log line says why."""
    broken_allowlist(tmp_path, monkeypatch)
    laptop.fix = ["deploy/kind/x.yaml"]  # a run allowed to fix alone would open this PR
    laptop.problems = [FIX_ALERT]
    lines = [laptop.check()]
    for _ in range(3):
        laptop.at += 5 * MIN
        lines.append(laptop.check())
    assert laptop.started == ["3f0c9a1e5b7d2c48"]
    assert "allowlist can't be read" in (laptop.modes[0] or "")
    (line,) = [line for line in lines if "started for" in line]
    assert "ticket only: The allowlist can't be read" in line
    assert "while parsing a flow sequence" in line  # the YAML parser's own words
    assert laptop.github.prs == []
    assert laptop.github.auto_merged == []


def test_the_slack_post_names_an_unparsable_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PT-333: a ticket-only run for this reason says so in its Slack post too."""
    broken_allowlist(tmp_path, monkeypatch)
    text = oncall.slack_text(FIX_ALERT, "ticket: PT-1 filed")
    assert "allowlist can't be read" in text
    assert "allowlist can't be read" in oncall.slack_text(FIX_ALERT, "")  # no ticket either


# --- the tool list can't reach a prod.yaml ---------------------------------------------------


def _allows(rules: list[str], command: str) -> bool:
    """Whether a Bash(...) rule matches the command, `*` matching anything (spaces too)."""
    from fnmatch import fnmatchcase

    return any(
        fnmatchcase(command, rule[len("Bash(") : -1]) for rule in rules if rule.startswith("Bash(")
    )


PROD, WT = "apps/shortly/envs/prod.yaml", ".claude/worktrees/oncall-a"
EDITS_TO_PROD = [
    f"sed -i '' s/a/b/ {PROD}", f"echo x > {PROD}", f"tee {PROD}", f"cp /tmp/x {PROD}",
    f"mv /tmp/x {PROD}", f"python3 -c 'open(\"{PROD}\",\"w\")'", f"perl -pi -e s/a/b/ {PROD}",
    f"git checkout origin/x -- {PROD}", f"git -C {WT} checkout x -- {PROD}",
    f"git -C {WT} add {PROD}", f"git -C {WT} commit -am x", f"git -C {WT} apply /tmp/p",
    f"git -C {WT} am /tmp/p", f"git -C {WT} cherry-pick abc", f"git -C {WT} reset --hard x",
    "git push origin HEAD:main", f"git -C {WT} push origin x:main",
    "gh pr merge 1 --squash --auto", "gh pr merge 1 --admin",
    f"gh api -X PUT repos/x/contents/{PROD}",
    "gh pr create --repo easypeasyops/platform --base main --head pt-1-x",
    "kubectl apply -f x", "kubectl edit deploy x",
]  # fmt: skip


def test_the_briefs_read_shapes_are_allowed() -> None:
    """The first unattended run (2026-12-12) was refused every read: `kubectl --context ...`
    and a quoted Prometheus URL matched no rule. The brief's shapes must."""
    rules = oncall.allowed_tools()
    for command in [
        "kubectl get applications -n argocd -o wide",
        "kubectl describe application oncall-drill-staging -n argocd",
        "curl -s 'http://prometheus.localhost:8090/api/v1/query?query=ALERTS%7Balertname%3D%22X%22%7D'",
        "curl -s http://prometheus.localhost:8090/api/v1/alerts",
        "curl -s 'http://servicemonitor.localhost:8090/api/problems'",
    ]:
        assert _allows(rules, command), command
    for command in ["kubectl -n argocd get applications", "kubectl delete ns x"]:
        assert not _allows(rules, command), command


def test_no_file_edit_tool_at_all() -> None:
    for alone in (False, True):
        tools = oncall.allowed_tools(alone)
        assert not any(t.startswith(("Edit", "Write", "MultiEdit", "NotebookEdit")) for t in tools)
    assert oncall.claude_command(alone=True)[oncall.claude_command().index("--tools") + 1] == (
        "Read,Grep,Glob,Bash"
    )


def test_no_rule_lets_the_agent_edit_a_prod_yaml_or_merge() -> None:
    rules = oncall.allowed_tools(alone=True)
    for command in EDITS_TO_PROD:
        assert not _allows(rules, command), command


def test_the_alone_rules_do_what_a_revert_needs_and_no_more() -> None:
    rules = oncall.allowed_tools(alone=True)
    wt, branch = ".claude/worktrees/oncall-pt-301", "oncall/pt-301-revert-gateway"
    for command in [
        "git fetch origin main",
        f"git worktree add -b {branch} {wt} origin/main",
        f"git -C {wt} revert --no-edit 12dbe85",
        f"git -C {wt} push -u origin HEAD",
        f"gh pr create --repo easypeasyops/platform --base main --head {branch}"
        " --title 'oncall: PT-301: x' --body b",
        f"git worktree remove {wt}",
    ]:
        assert _allows(rules, command), command
        assert not _allows(oncall.allowed_tools(), command), f"not alone, yet allowed: {command}"
    reads = {"Bash(git log *)", "Bash(git show *)"}
    assert set(rules) - set(oncall.allowed_tools()) == {
        r for r in rules if r.startswith(("Bash(git ", "Bash(gh ")) and r not in reads
    }
    assert len(set(rules) - set(oncall.allowed_tools())) == 6


# --- PT-231: an app's problem is an issue in its repo ----------------------------------------

LINKS_ISSUE = "https://github.com/easypeasyops/links/issues/42"
APP_ANSWER = ANSWER.replace("pr: https://github.com/easypeasyops/platform/pull/801", "pr: none")
APP_ANSWER += f"\nissue: {LINKS_ISSUE}"
LINKS = "easypeasyops/links"


def test_an_apps_namespace_maps_to_its_repo_and_the_platforms_to_none() -> None:
    assert oncall.app_repo("shortly-staging") == LINKS  # apps/shortly/envs/staging.yaml
    assert oncall.app_repo("shortly-prod") == LINKS
    assert oncall.app_repo("servicemonitor-ops") is None  # its values are the platform's
    assert oncall.app_repo("monitoring") is None
    assert oncall.app_repo(None) is None


def test_an_app_outside_the_org_has_no_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / "apps/elsewhere/envs/staging.yaml"
    env.parent.mkdir(parents=True)
    env.write_text("app: elsewhere\nenv: staging\nvalues:\n  repoURL: https://github.com/x/y.git\n")
    monkeypatch.setattr(oncall, "ROOT", tmp_path)
    assert oncall.app_repo("elsewhere-staging") is None


def test_the_prompt_names_the_apps_repo_or_keeps_it_in_pt() -> None:
    assert f"the app's repo is {LINKS}" in oncall.prompt(ALERT)
    platform = {**ALERT, "namespace": "monitoring"}
    assert "no app's in the easypeasyops org: the platform's, PT only" in oncall.prompt(platform)


def test_the_app_rules_come_only_with_an_apps_repo_and_only_for_it() -> None:
    assert oncall.allowed_tools() == oncall.allowed_tools(repo=None)
    rules = oncall.allowed_tools(repo=LINKS)
    added = set(rules) - set(oncall.allowed_tools())
    assert added == {f"Bash(gh issue {verb} --repo {LINKS} *)"
                     for verb in ("list", "view", "create", "comment", "reopen")} | {
        f"Bash(gh pr {verb} --repo {LINKS} *)" for verb in ("list", "view")
    } | {"mcp__claude_ai_Atlassian_MCP__editJiraIssue"}  # fmt: skip
    command = oncall.claude_command(repo=LINKS)
    assert command[command.index("--allowedTools") + 1].split(",") == rules
    for needed in [
        f'gh issue list --repo {LINKS} --state all --search "x in shortly-staging" --json url',
        f"gh issue view --repo {LINKS} 42",
        f"gh issue create --repo {LINKS} --title 'x in shortly-staging: y' --body b",
        f"gh issue comment --repo {LINKS} 42 --body b",
        f"gh issue reopen --repo {LINKS} 42",
        f"gh pr list --repo {LINKS} --state merged --limit 10 --json number,title,mergedAt,url",
        f"gh pr view --repo {LINKS} 12 --json files",
    ]:
        assert _allows(rules, needed), needed


APP_REPO_WRITES = [
    f"gh pr create --repo {LINKS} --base main --head x", "gh pr create --base main --head x",
    f"gh issue develop --repo {LINKS} 42 --checkout", f"gh issue close --repo {LINKS} 42",
    f"gh issue edit --repo {LINKS} 42 --body b", f"gh issue delete --repo {LINKS} 42",
    f"gh issue transfer --repo {LINKS} 42 x", f"gh api -X PUT repos/{LINKS}/contents/a",
    f"gh api repos/{LINKS}/pulls -f head=x", f"gh repo clone {LINKS}", f"gh repo edit {LINKS}",
    f"gh release create --repo {LINKS} v1", f"gh workflow run --repo {LINKS} x",
    "gh issue create --repo easypeasyops/platform --title x",
    "gh issue create --repo easypeasyops/links-other --title x",
    "gh issue create --repo other-org/links --title x",
    f"git clone https://github.com/{LINKS}", f"git -C {WT} push origin HEAD",
    "echo x > apps/shortly/deploy/envs/staging.yaml", "tee x", "cp a b",
    f"gh pr merge --repo {LINKS} 3", f"gh pr edit --repo {LINKS} 3 --body b",
]  # fmt: skip


def test_no_app_rule_can_open_a_pr_or_touch_a_file() -> None:
    added = [r for r in oncall.allowed_tools(repo=LINKS) if r not in oncall.allowed_tools()]
    for command in APP_REPO_WRITES + EDITS_TO_PROD:
        assert not _allows(added, command), command
    for rule in added:
        reads = ("Bash(gh issue ", "Bash(gh pr list ", "Bash(gh pr view ")
        assert rule == "mcp__claude_ai_Atlassian_MCP__editJiraIssue" or rule.startswith(reads)
    assert not any(t.startswith(("Edit", "Write")) for t in oncall.allowed_tools(True, LINKS))


def test_the_runs_app_issue_is_kept_and_closed_once_its_problem_clears(laptop: Laptop) -> None:
    laptop.answer = APP_ANSWER
    settle(laptop, ALERT)
    state = json.loads((laptop.state / "state.json").read_text())
    assert state["app_issues"] == {LINKS_ISSUE: ALERT["id"]}
    laptop.every_5_minutes(60)  # still listed: stays open
    assert laptop.github.closed == []
    laptop.problems = [oncall.monitor_problem(oncall.MONITOR_UNREACHABLE, "down")]
    laptop.every_5_minutes(10)  # the list can't be read: nothing has cleared
    assert laptop.github.closed == []
    laptop.problems = []
    laptop.every_5_minutes(5)
    assert laptop.github.closed == [LINKS_ISSUE]
    laptop.every_5_minutes(30)
    assert laptop.github.closed == [LINKS_ISSUE]  # once
    state = json.loads((laptop.state / "state.json").read_text())
    assert state["app_issues"] == {}


def test_a_problem_back_after_its_issue_closed_tracks_the_same_issue(laptop: Laptop) -> None:
    laptop.answer = APP_ANSWER  # the run found the closed issue and reopened it
    settle(laptop, ALERT)
    laptop.problems = []
    laptop.every_5_minutes(5)
    settle(laptop, ALERT)
    assert laptop.started == [ALERT["id"]] * 2
    state = json.loads((laptop.state / "state.json").read_text())
    assert state["app_issues"] == {LINKS_ISSUE: ALERT["id"]}


def test_a_paused_check_still_closes_a_cleared_issue(laptop: Laptop) -> None:
    laptop.answer = APP_ANSWER
    settle(laptop, ALERT)
    oncall.pause("drill", laptop.at)
    laptop.problems = []
    laptop.every_5_minutes(5)
    assert laptop.github.closed == [LINKS_ISSUE]


def test_an_issue_outside_the_problems_app_repo_is_not_kept(laptop: Laptop) -> None:
    laptop.answer = ANSWER + "\nissue: https://github.com/easypeasyops/platform/issues/7"
    settle(laptop, ALERT)
    state = json.loads((laptop.state / "state.json").read_text())
    assert state["app_issues"] == {}
    laptop.answer = APP_ANSWER
    settle(laptop, {**ALERT, "id": "monitoring1", "namespace": "monitoring"})
    state = json.loads((laptop.state / "state.json").read_text())
    assert state["app_issues"] == {}


# --- PT-242: an Argo CD alert has no namespace; its Application names the app ------------------

DRILL = "easypeasyops/oncall-drill"
DRILL_ISSUE = f"https://github.com/{DRILL}/issues/5"
ARGO_APP_ALERT = {**ARGO_ALERT, "name": "ArgoCDAppUnhealthy", "application": "oncall-drill-staging"}
DRILL_ANSWER = APP_ANSWER.replace(LINKS_ISSUE, DRILL_ISSUE)


def test_an_argo_alert_maps_to_its_applications_repo() -> None:
    assert oncall.problem_repo(ARGO_APP_ALERT) == DRILL
    text = oncall.prompt(ARGO_APP_ALERT)
    assert f"the app's repo is {DRILL}" in text
    (line,) = [ln for ln in text.splitlines() if "the app's repo is" in ln]
    assert "None" not in line
    assert "is an app's namespace" not in text.split("## This run")[1]
    assert oncall.app_issue(ARGO_APP_ALERT, DRILL_ANSWER) == DRILL_ISSUE
    assert oncall.app_issue(ARGO_APP_ALERT, APP_ANSWER) is None  # links' issue isn't drill's


def test_an_argo_alert_without_an_application_stays_the_platforms() -> None:
    for problem in (ARGO_ALERT, {**ARGO_APP_ALERT, "application": None}):
        assert oncall.problem_repo(problem) is None
        assert "no app's in the easypeasyops org: the platform's, PT only" in oncall.prompt(problem)
        assert oncall.app_issue(problem, DRILL_ANSWER) is None


def test_a_namespace_still_wins_over_an_application() -> None:
    assert oncall.problem_repo(ALERT) == LINKS
    assert oncall.problem_repo({**ALERT, "application": "oncall-drill-staging"}) == LINKS
    assert oncall.problem_repo({**ALERT, "namespace": "monitoring"}) is None


def test_the_app_issue_of_an_argo_alert_is_kept_through_the_run(laptop: Laptop) -> None:
    laptop.answer = DRILL_ANSWER
    settle(laptop, ARGO_APP_ALERT)
    state = json.loads((laptop.state / "state.json").read_text())
    assert state["app_issues"] == {DRILL_ISSUE: ARGO_APP_ALERT["id"]}


def test_the_slack_post_links_the_app_issue() -> None:
    assert oncall.slack_text(ALERT, APP_ANSWER).endswith(f", app issue {LINKS_ISSUE}")
    assert "app issue" not in oncall.slack_text(ALERT, ANSWER)


def test_the_brief_sends_an_apps_cause_to_its_repo_and_keeps_a_refused_pod_here() -> None:
    brief = (ROOT / "scripts/oncall/brief.md").read_text()
    for part in ["Alert", "Since", "Evidence", "The change the app needs"]:
        assert f"**{part}**" in brief
    assert "admission policy refused" in brief
    assert "issue: <the app issue's URL>|none" in brief
    assert "Never a PR or a file change in an app's repo" in brief


# --- the allowlist's class, alone_if and writes, enforced (PT-323) ----------------------------


def alert(name: str, labels: dict[str, str] | None) -> dict[str, Any]:
    return {**FIX_ALERT, "name": name, "labels": labels}


STAGING = {"alertname": "ArgoCDSyncFailed", "name": "shortly-staging"}


@pytest.mark.parametrize(
    ("problem", "why"),
    [
        (alert("ArgoCDAppOutOfSync", STAGING), "says ArgoCDAppOutOfSync is propose"),
        (
            alert("SLOErrorBudgetBurn", STAGING),
            "SLOErrorBudgetBurn isn't an alert in the allowlist",
        ),
        (alert("ArgoCDSyncFailed", {**STAGING, "name": "shortly-prod"}), "not 'shortly-prod'"),
        (alert("ArgoCDSyncFailed", {"alertname": "ArgoCDSyncFailed"}), "matches *-staging, not ''"),
        (alert("ArgoCDSyncFailed", None), "the problem carries no labels"),
        ({**CRONJOB, "labels": None}, "purge isn't an alert in the allowlist"),
    ],
)
def test_a_run_the_allowlist_doesnt_let_fix_alone_only_tickets(
    problem: dict[str, Any], why: str
) -> None:
    assert why in (oncall.only_ticket({}, [], problem, T0) or "")


def test_an_ignore_alert_only_tickets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listed = (oncall.ONCALL / "allowlist.yaml").read_text()
    (tmp_path / "allowlist.yaml").write_text(
        listed.replace(
            "  ArgoCDAppOutOfSync:\n    class: propose", "  ArgoCDAppOutOfSync:\n    class: ignore"
        )
    )
    monkeypatch.setattr(oncall, "ONCALL", tmp_path)
    why = oncall.only_ticket({}, [], alert("ArgoCDAppOutOfSync", STAGING), T0)
    assert "says ArgoCDAppOutOfSync is ignore" in (why or "")


def test_an_alone_alert_whose_label_matches_may_fix_alone_with_its_actions() -> None:
    assert oncall.only_ticket({}, [], FIX_ALERT, T0) is None
    assert "with revert-merge or rollback-staging" in oncall.prompt(FIX_ALERT)


def test_a_propose_alert_gets_the_ticket_only_prompt_and_tools(laptop: Laptop) -> None:
    settle(laptop, alert("ArgoCDAppOutOfSync", STAGING))
    assert "is propose" in (laptop.modes[0] or "")


def test_a_pr_that_changes_a_path_outside_its_actions_writes_is_held(laptop: Laptop) -> None:
    pr = own_pr(laptop, laptop.at)
    state = json.loads((laptop.state / "state.json").read_text())
    state["pr_writes"][str(pr["number"])] = ["apps/*/deploy/envs/staging.yaml"]
    (laptop.state / "state.json").write_text(json.dumps(state))
    laptop.check()
    laptop.every_5_minutes(10)
    assert laptop.github.auto_merged == []
    assert (laptop.state / "paused").exists()
    (post,) = laptop.posts
    assert "deploy/kind/gateway/x.yaml, outside what its problem's actions may write" in post


def test_a_pr_no_run_tied_to_a_problem_is_held(laptop: Laptop) -> None:
    laptop.github.open_pr(laptop.at)
    laptop.check()
    assert laptop.github.auto_merged == []
    assert "outside what its problem's actions may write" in laptop.posts[0]


def test_a_pr_from_a_run_that_may_only_ticket_is_held_whatever_its_class(laptop: Laptop) -> None:
    """A run that only tickets for another reason than its class (its fix was reverted) gets
    no writes for a PR it opens anyway."""
    (laptop.state / "state.json").write_text(json.dumps({"reverted": [FIX_ALERT["id"]]}))
    laptop.fix, laptop.rogue = ["deploy/kind/x.yaml"], True
    settle(laptop, FIX_ALERT)
    assert "was reverted" in (laptop.modes[0] or "")
    assert laptop.github.auto_merged == []
    assert "outside what its problem's actions may write" in laptop.posts[0]


# --- PT-384: a drill's ticket is labelled drill, a real failure's incident ----------------------

_drill_spec = importlib.util.spec_from_file_location("drill", ROOT / "scripts/oncall-drill.py")
assert _drill_spec
assert _drill_spec.loader
drill = importlib.util.module_from_spec(_drill_spec)
_drill_spec.loader.exec_module(drill)

IN_DRILL_NAMESPACE = {**ALERT, "namespace": "oncall-drill-staging"}


@pytest.fixture
def drill_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """A live process that looks like a drill in `ps`, and the check's state in tmp_path."""
    monkeypatch.setattr(oncall, "STATE", tmp_path)
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)", "scripts/oncall-drill.py"]
    with subprocess.Popen(sleeper) as process:
        yield process.pid
        process.kill()


def lock(state: Path, monkeypatch: pytest.MonkeyPatch, pid: int, fault: str) -> None:
    """The lock as the drill itself writes it, so its format can't drift from what's read."""
    monkeypatch.setattr(drill, "STATE", state)
    monkeypatch.setattr(drill, "LOCK", state / "drill.lock")
    with monkeypatch.context() as patched:
        patched.setattr(drill.os, "getpid", lambda: pid)
        drill.write_lock(fault, "20261227T193016", "2026-12-27T19:30:16-08:00", "PT-232")


def labels_in_prompt(problem: dict[str, Any]) -> tuple[str, str]:
    """The label a run is told to search by, and the one it is told to file with."""
    text = oncall.prompt(problem)
    assert "{label}" not in text
    search = re.search(r"labels = (\S+) AND statusCategory != Done", text)
    file = re.search(r"labels `(\S+)`, `platform` and\s+`oncall-agent`", text)
    assert search
    assert file
    return search[1], file[1]


@pytest.mark.parametrize("fault", ["refused", "canary", "platform", "decoy"])
@pytest.mark.parametrize("problem", [ARGO_APP_ALERT, IN_DRILL_NAMESPACE])
def test_a_problem_in_the_drills_namespace_is_a_drill_only_while_one_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drill_pid: int, fault: str,
    problem: dict[str, Any],
) -> None:  # fmt: skip
    assert labels_in_prompt(problem) == ("incident", "incident")
    lock(tmp_path, monkeypatch, drill_pid, fault)
    assert labels_in_prompt(problem) == ("drill", "drill")
    (tmp_path / "drill.lock").unlink()
    assert labels_in_prompt(problem) == ("incident", "incident")


def test_a_real_failure_elsewhere_during_a_drill_is_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drill_pid: int
) -> None:
    lock(tmp_path, monkeypatch, drill_pid, "decoy")
    # another namespace, another app's Application, and an Argo CD alert that names none
    for problem in (ALERT, FIX_ALERT, ARGO_ALERT, {**ALERT, "namespace": "oncall-drill-canary"}):
        assert labels_in_prompt(problem) == ("incident", "incident")


def test_the_slack_drill_labels_nothing_a_drill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drill_pid: int
) -> None:
    """Its alert reads the same as a real failed send, and it leaves the namespace alone."""
    lock(tmp_path, monkeypatch, drill_pid, "slack")
    refused = {**ALERT, "namespace": "monitoring", "name": "AlertmanagerFailedToSendAlerts"}
    for problem in (refused, IN_DRILL_NAMESPACE):
        assert labels_in_prompt(problem) == ("incident", "incident")


def test_a_stale_locks_problem_is_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drill_pid: int
) -> None:
    ended = subprocess.Popen(["true"])
    ended.wait()
    lock(tmp_path, monkeypatch, ended.pid, "canary")
    assert labels_in_prompt(ARGO_APP_ALERT) == ("incident", "incident")
    lock(tmp_path, monkeypatch, os.getpid(), "canary")  # its pid went to another program
    assert labels_in_prompt(ARGO_APP_ALERT) == ("incident", "incident")


@pytest.mark.parametrize(
    "text",
    ["", "{", "staging a failure by hand", "[]", "null", "{}", '{"pid": "x", "fault": "canary"}',
     '{"pid": PID}', '{"pid": PID, "fault": "other"}',
     "pid PID, canary drill (PT-232), since 2026-12-16T22:10:00-08:00"],
)  # fmt: skip
def test_a_lock_that_cant_be_read_is_an_incident(tmp_path: Path, drill_pid: int, text: str) -> None:
    (tmp_path / "drill.lock").write_text(text.replace("PID", str(drill_pid)))
    assert labels_in_prompt(ARGO_APP_ALERT) == ("incident", "incident")


def test_the_check_and_the_drill_agree_on_what_a_drill_breaks() -> None:
    assert oncall.DRILL_PLACE == drill.NAMESPACE
    assert set(oncall.DRILL_FAULTS) == {*drill.APP_FAULTS, *drill.TURNS} - {"app"}
