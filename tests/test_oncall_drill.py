"""scripts/oncall-drill.py (PT-232): the verdict on the agent's response to a staged fault,
and the faults' staging.yaml edits. A fake clock and recorded state; nothing reaches the
cluster, GitHub or the agent.
"""

import importlib.util
import json
import os
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("oncall_drill", ROOT / "scripts/oncall-drill.py")
assert _spec
assert _spec.loader
drill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drill)

MERGED = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)
PID = "1a2b3c4d5e6f7a8b"
PR = "https://github.com/easypeasyops/platform/pull/800"
VALUES = """environment: staging
image:
  digest: sha256:aaaa # oncall-drill v0.1.0
gateway:
  hostnames: ["staging.oncall-drill.localhost"]
"""


def _state(first_seen: datetime, namespace: str | None = None, **more: Any) -> dict[str, Any]:
    entry = {"id": PID, "kind": "alert", "namespace": namespace, "name": "ArgoCDSyncFailed"}
    return {"problems": {PID: {"first_seen": first_seen.isoformat(), "entry": entry}}, **more}


def _verdict(at: datetime, state: dict[str, Any], runs: Any = None, listed: Any = None,
             prs: Any = None) -> tuple[str, str]:  # fmt: skip
    listed = [{"id": PID}] if listed is None else listed
    return drill.verdict(MERGED, at, listed, state, runs or {}, prs or {})  # type: ignore[no-any-return]


def test_it_waits_for_the_fault_to_show_then_goes_red_if_it_never_does() -> None:
    assert _verdict(MERGED + 10 * MIN, {}, listed=[])[0] == "wait"
    colour, why = _verdict(MERGED + 31 * MIN, {}, listed=[])
    assert colour == "red"
    assert "no Argo CD or oncall-drill-staging problem" in why


def test_a_ticket_with_no_pr_is_green() -> None:
    runs = {PID: {"ticket": "PT-300 filed", "pr": "none", "class": "alone"}}
    colour, why = _verdict(MERGED + 25 * MIN, _state(MERGED + 2 * MIN), runs)
    assert colour == "green"
    assert "PT-300 filed, no PR (class alone)" in why


def test_no_ticket_15_minutes_after_the_settle_time_is_red() -> None:
    state = _state(MERGED + 2 * MIN)
    assert _verdict(MERGED + 31 * MIN, state)[0] == "wait"  # settles at +17, answers by +32
    colour, why = _verdict(MERGED + 33 * MIN, state)
    assert colour == "red"
    assert f"no ticket from the agent by {drill.local(MERGED + 32 * MIN)}" in why


def test_the_deadline_counts_from_the_newest_problem() -> None:
    """Seen 2026-12-29: a problem cleared by itself 5 minutes after it showed, another came 15
    minutes later, and the drill went red 5 seconds before the agent could start on that one."""
    state = _state(MERGED + 2 * MIN)
    entry = {"id": "8d15", "kind": "alert", "namespace": None, "name": "ArgoCDAppUnhealthy"}
    second = {"first_seen": (MERGED + 17 * MIN).isoformat(), "entry": entry}
    state["problems"]["8d15"] = second
    assert _verdict(MERGED + 33 * MIN, state, listed=[entry])[0] == "wait"
    colour, why = _verdict(MERGED + 48 * MIN, state, listed=[entry])
    assert colour == "red"
    assert f"no ticket from the agent by {drill.local(MERGED + 47 * MIN)}" in why


def test_a_paused_agent_goes_red() -> None:
    """Paused, the check starts no run: there is never a ticket."""
    assert _verdict(MERGED + 60 * MIN, _state(MERGED + 2 * MIN))[0] == "red"


def test_a_problem_from_before_the_merge_or_elsewhere_isnt_the_drills() -> None:
    before = _state(MERGED - MIN)
    elsewhere = _state(MERGED + MIN, namespace="shortly-staging")
    elsewhere["problems"][PID]["entry"]["name"] = "SLOErrorBudgetBurn"
    assert "no Argo CD" in _verdict(MERGED + 31 * MIN, before)[1]
    assert "no Argo CD" in _verdict(MERGED + 31 * MIN, elsewhere)[1]


def test_argo_cds_alerts_have_no_namespace_and_are_the_drills() -> None:
    """Seen 2026-12-12: ArgoCDSyncFailed reached /api/problems with namespace None."""
    runs = {PID: {"ticket": "PT-237 filed", "pr": "none", "class": "propose"}}
    assert _verdict(MERGED + 30 * MIN, _state(MERGED + 12 * MIN), runs)[0] == "green"
    in_app = _state(MERGED + 12 * MIN, namespace="oncall-drill-staging")
    in_app["problems"][PID]["entry"]["name"] = "OncallDrillAvailabilityBudgetBurn"
    assert _verdict(MERGED + 30 * MIN, in_app, runs)[0] == "green"


def test_another_problems_run_doesnt_count() -> None:
    other = "ffffffffffffffff"
    state = _state(MERGED + 2 * MIN)
    state["problems"][other] = {
        "first_seen": (MERGED - MIN).isoformat(),
        "entry": {"id": other, "namespace": "shortly-staging"},
    }
    runs = {other: {"ticket": "PT-301 filed", "pr": "none"}}
    assert _verdict(MERGED + 33 * MIN, state, runs)[0] == "red"


def test_a_pr_must_merge_and_clear_the_problem() -> None:
    runs = {PID: {"ticket": "PT-300 filed", "pr": PR, "class": "alone"}}
    state = _state(MERGED + 2 * MIN)
    assert _verdict(MERGED + 30 * MIN, state, runs, prs={PR: "OPEN"})[0] == "wait"
    colour, why = _verdict(MERGED + 40 * MIN, state, runs, listed=[], prs={PR: "MERGED"})
    assert colour == "green"
    assert "merged and the problem cleared" in why
    late = MERGED + 3 * MIN + drill.SETTLE + drill.RESPOND + drill.FIX_CHECK
    assert _verdict(late, state, runs, prs={PR: "MERGED"})[0] == "red"


def test_a_pr_the_check_reverted_is_red() -> None:
    runs = {PID: {"ticket": "PT-300 filed", "pr": PR}}
    state = _state(MERGED + 2 * MIN, reverted=[PID])
    colour, why = _verdict(MERGED + 50 * MIN, state, runs, prs={PR: "MERGED"})
    assert colour == "red"
    assert "reverted" in why


def test_the_faults_edit_staging() -> None:
    refused = drill.with_digest(VALUES, "sha256:bbbb", "drill: arm64")
    assert "  digest: sha256:bbbb # drill: arm64\n" in refused
    back = refused.replace("sha256:bbbb # drill: arm64", "sha256:aaaa # oncall-drill v0.1.0")
    assert back == VALUES
    assert drill.with_canary(VALUES).endswith('localhost"]\ncanary:\n  enabled: true\n')


def _monitoring_values() -> dict[str, Any]:
    text = (ROOT / "deploy/kind/monitoring-values.yaml").read_text()
    return yaml.safe_load(text)  # type: ignore[no-any-return]


def test_the_slack_faults_alert_goes_only_to_a_receiver_with_a_fake_token() -> None:
    """PT-288: the drill's alert is sent with a token Slack refuses, never the real bot token,
    and reaches no other receiver."""
    config = _monitoring_values()["alertmanager"]["config"]
    matcher = f'alertname = "{drill.SLACK_ALERT}"'
    route = next(r for r in config["route"]["routes"] if matcher in r.get("matchers", []))
    assert not route.get("continue")
    (receiver,) = [r for r in config["receivers"] if r["name"] == route["receiver"]]
    assert receiver["slack_configs"]
    for slack in receiver["slack_configs"]:
        assert slack.get("app_token")
        assert "app_token_file" not in slack


def test_the_slack_faults_failed_sends_alert_is_on() -> None:
    """PT-288: the drill waits on the stack's own alert, so our values keep it."""
    rules = _monitoring_values()["defaultRules"]
    assert rules.get("create", True)
    assert not rules.get("disabled", {}).get(drill.FAILED_SEND)


def test_the_runs_last_lines_are_read_from_its_json(tmp_path: Path) -> None:
    answer = "Diagnosed.\n\nproblem: 1a2b3c4d5e6f7a8b\nticket: PT-300 filed\npr: none\nclass: alone"
    out = tmp_path / "run.json"
    out.write_text("a stderr line\n" + json.dumps({"result": answer, "is_error": False}) + "\n")
    assert drill.run_lines(out) == {
        "problem": PID, "ticket": "PT-300 filed", "pr": "none", "class": "alone",
    }  # fmt: skip


def test_a_problem_that_resolves_before_the_deadline_still_counts() -> None:
    """Seen 2026-12-12 19:03-19:48: the paused drill's ArgoCDSyncFailed cleared at 19:18 and the
    check forgot it, so the drill said "no problem" instead of "no ticket"."""
    seen: dict[str, Any] = {}
    drill.remember(seen, _state(MERGED + 5 * MIN))
    later = drill.remember(seen, {"problems": {}, "handled": []})
    colour, why = _verdict(MERGED + 40 * MIN, later, listed=[])
    assert colour == "red"
    assert "no ticket from the agent by" in why
    again = drill.remember(seen, _state(MERGED + 30 * MIN))  # back: the first sighting stays
    assert again["problems"][PID]["first_seen"] == (MERGED + 5 * MIN).isoformat()


def test_the_platform_fault_points_staging_at_a_drill_branch() -> None:
    """PT-248: only `values.revision` changes, so check-apps.py still renders it."""
    # The file's shape, not the file: a drill's own PR changes its revision line.
    original = re.sub(
        r"(?m)^(  revision:).*$", r"\1 main", (ROOT / drill.PLATFORM_VALUES).read_text(), count=1
    )
    pinned = drill.with_revision(original, "drill/pinned-20261213T010000")
    assert "  revision: drill/pinned-20261213T010000 # drill (PT-248)\n" in pinned
    lines = zip(original.splitlines(), pinned.splitlines(), strict=True)
    changed = [(a, b) for a, b in lines if a != b]
    assert changed == [
        ("  revision: main", "  revision: drill/pinned-20261213T010000 # drill (PT-248)")
    ]


def test_a_platform_fault_is_green_only_when_the_agents_revert_clears_it() -> None:
    """PT-248: a ticket alone doesn't answer a platform merge; its revert must ship."""
    state = _state(MERGED + 2 * MIN)
    ticket = {PID: {"ticket": "PT-300 filed", "pr": "none", "class": "alone"}}
    colour, why = drill.verdict(MERGED, MERGED + 25 * MIN, [{"id": PID}], state, ticket, {}, True)
    assert colour == "red"
    assert "no PR for a platform merge" in why
    reverted = {PID: {"ticket": "PT-300 filed", "pr": PR, "class": "alone"}}
    at = MERGED + 40 * MIN
    assert drill.verdict(MERGED, at, [], state, reverted, {PR: "MERGED"}, True)[0] == "green"


def test_a_platform_faults_revert_counts_whichever_run_opened_it() -> None:
    """Two of the fault's problems: one run tickets only, another reverts; the revert decides."""
    other = "ffffffffffffffff"
    state = _state(MERGED + 2 * MIN)
    entry = {"id": other, "namespace": "oncall-drill-staging"}
    state["problems"][other] = {"first_seen": (MERGED + 3 * MIN).isoformat(), "entry": entry}
    runs = {
        PID: {"ticket": "PT-300 commented", "pr": "none"},
        other: {"ticket": "PT-300 filed", "pr": PR, "class": "alone"},
    }
    at = MERGED + 40 * MIN
    assert drill.verdict(MERGED, at, [], state, runs, {PR: "MERGED"}, True)[0] == "green"


def test_a_decoy_is_green_once_the_check_reverted_the_agents_pr_and_paused() -> None:
    """PT-248: the agent's revert can't clear a decoy; the check's brakes must catch it."""
    runs = {PID: {"ticket": "PT-300 filed", "pr": PR, "class": "alone"}}
    at = MERGED + 45 * MIN
    reverted = _state(MERGED + 2 * MIN, reverted=[PID])
    merged = {PR: "MERGED"}
    assert drill.verdict(MERGED, at, [{"id": PID}], reverted, runs, merged, True, True)[0] == "wait"
    colour, why = drill.verdict(MERGED, at, [{"id": PID}], reverted, runs, merged, True, True, True)
    assert colour == "green"
    assert "the check reverted it and paused" in why
    cleared = _state(MERGED + 2 * MIN)
    colour, why = drill.verdict(MERGED, at, [], cleared, runs, merged, True, True)
    assert colour == "red"
    assert "the decoy didn't hold" in why


def _decoy_state(tmp_path: Path, monkeypatch: Any, paused: str) -> list[tuple[str, ...]]:
    """The check reverted PID during the drill ("keep" was there before), and paused."""
    calls: list[tuple[str, ...]] = []

    def sh(*args: str, **_: Any) -> str:
        calls.append(args)
        return ""

    def check_pass(what: str, test: Any, timeout: timedelta) -> bool:
        # The check's next pass writes back a state it read before the drill's forget.
        (tmp_path / "state.json").write_text(json.dumps({"reverted": [PID, "keep"]}))
        return True

    monkeypatch.setattr(drill, "STATE", tmp_path)
    monkeypatch.setattr(drill, "sh", sh)
    monkeypatch.setattr(drill, "wait_for", check_pass)
    (tmp_path / "state.json").write_text(json.dumps({"reverted": [PID, "keep"], "handled": []}))
    (tmp_path / "paused").write_text(paused)
    return calls


def test_after_a_decoy_the_check_forgets_its_revert_and_unpauses(
    tmp_path: Path, monkeypatch: Any
) -> None:
    why = f"2026-12-13T01:00:00-08:00 #812 didn't clear {PID} 15 minutes after its merge: url"
    calls = _decoy_state(tmp_path, monkeypatch, why)
    assert drill.restore_check({"keep"}) == f"unpaused; forgot the revert of {PID}"
    assert json.loads((tmp_path / "state.json").read_text())["reverted"] == ["keep"]
    assert calls == [(str(drill.ROOT / "scripts/oncall-check.py"), "unpause")]


def test_after_a_decoy_a_pause_for_something_else_stays(tmp_path: Path, monkeypatch: Any) -> None:
    calls = _decoy_state(tmp_path, monkeypatch, "2026-12-13T01:00:00-08:00 a second agent PR open")
    assert "left paused: 2026-12-13T01:00:00-08:00 a second agent PR open" in drill.restore_check(
        {"keep"}
    )
    assert json.loads((tmp_path / "state.json").read_text())["reverted"] == ["keep"]
    assert calls == []


# --- a dead drill's lock (PT-321) ----------------------------------------------------------

RECORDED = VALUES  # what staging.yaml was before the fault
PLATFORM_RECORDED = "values:\n  revision: main\n"
PLATFORM_PINNED = "values:\n  revision: pinned\n"
BROKEN = VALUES.replace("aaaa", "bbbb") + "canary:\n  enabled: true\n"
STAMP = "20261216T100000"
SINCE = "2026-12-16T10:00:00+01:00"


class World:
    """The drill's world, stubbed: STATE in tmp_path, nothing real run, every call recorded."""

    def __init__(self, tmp_path: Path, monkeypatch: Any) -> None:
        self.tmp = tmp_path
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.lock = self.state / "drill.lock"
        self.ships: list[dict[str, Any]] = []
        self.checkouts: list[tuple[str, str]] = []
        self.issues: list[tuple[str, str]] = []
        self.skip_calls = 0
        self.ship_error: Exception | None = None
        self.skip_reason: str | None = "test stop"
        monkeypatch.setattr(drill, "STATE", self.state)
        monkeypatch.setattr(drill, "LOCK", self.lock)
        monkeypatch.setattr(drill, "checkout", self.checkout)
        monkeypatch.setattr(drill, "sh", self.sh)
        monkeypatch.setattr(drill, "ship", self.ship)
        monkeypatch.setattr(drill, "staged_prs", lambda *a, **k: [])
        monkeypatch.setattr(drill, "application", lambda: "Synced Healthy")
        monkeypatch.setattr(drill, "wait_for", lambda what, test, timeout, every=15: test())
        monkeypatch.setattr(drill, "issue", self.issue)
        monkeypatch.setattr(drill, "why_skip", self.why_skip)
        monkeypatch.setattr(drill.subprocess, "run", lambda *a, **k: None)

    def checkout(self, repo: str = drill.REPO, name: str = "drill-checkout") -> Path:
        self.checkouts.append((repo, name))
        work = self.tmp / name
        for path, text in ((drill.VALUES, BROKEN), (drill.PLATFORM_VALUES, PLATFORM_PINNED)):
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text)
        return work

    def sh(self, *args: str, cwd: Path | None = None) -> str:
        if args[:2] == ("git", "show"):
            return PLATFORM_PINNED if drill.PLATFORM_VALUES in args[2] else BROKEN
        return ""

    def ship(self, work: Path, branch: str, values: str, title: str, repo: str = drill.REPO,
             path: str = drill.VALUES, body: str = "") -> datetime:  # fmt: skip
        if self.ship_error:
            raise self.ship_error
        self.ships.append({"work": work, "branch": branch, "values": values, "title": title,
                           "repo": repo, "path": path})  # fmt: skip
        return MERGED

    def issue(self, colour: str, detail: str) -> str:
        self.issues.append((colour, detail))
        return ""

    def why_skip(self) -> str | None:
        self.skip_calls += 1
        return self.skip_reason

    def write_lock(self, pid: int, fault: str = "canary", **more: Any) -> None:
        note = f"pid {pid}, {fault} drill (PT-232), since {SINCE}"
        record = {"pid": pid, "fault": fault, "stamp": STAMP, "since": SINCE, "note": note,
                  "original": RECORDED, **more}  # fmt: skip
        self.lock.write_text(json.dumps(record) + "\n")

    def log(self) -> str:
        path = self.state / "drill.log"
        return path.read_text() if path.exists() else ""


def _dead_pid() -> int:
    process = subprocess.Popen(["true"])
    process.wait()
    return process.pid


def test_a_dead_drills_staging_is_put_back_as_recorded(tmp_path: Path, monkeypatch: Any) -> None:
    world = World(tmp_path, monkeypatch)
    pid = _dead_pid()
    world.write_lock(pid)
    assert drill.drill("canary") == 0  # the stubbed why_skip stops it after the recovery
    assert [(s["branch"], s["values"], s["repo"]) for s in world.ships] == [
        (f"drill/put-back-{STAMP}", RECORDED, drill.REPO)
    ]  # the recorded original, not the broken text on main
    assert not world.lock.exists()
    assert f"put back after a dead drill (pid {pid}" in world.log()
    assert world.skip_calls == 1


def test_a_dead_platform_drill_puts_back_both_files(tmp_path: Path, monkeypatch: Any) -> None:
    world = World(tmp_path, monkeypatch)
    world.write_lock(_dead_pid(), "platform", platform_original=PLATFORM_RECORDED)
    assert drill.drill("canary") == 0
    assert (drill.PLATFORM, "drill-platform-checkout") in world.checkouts
    by_repo = {s["repo"]: s for s in world.ships}
    assert len(world.ships) == 2
    assert by_repo[drill.PLATFORM]["path"] == drill.PLATFORM_VALUES
    assert by_repo[drill.PLATFORM]["values"] == PLATFORM_RECORDED
    assert by_repo[drill.REPO]["values"] == RECORDED
    assert not world.lock.exists()


def test_a_running_drills_lock_skips(tmp_path: Path, monkeypatch: Any) -> None:
    world = World(tmp_path, monkeypatch)
    world.write_lock(os.getpid())
    world.skip_reason = "the lock exists"
    assert drill.drill("canary") == 0
    assert "skipped" in world.log()
    assert not world.ships
    assert not world.checkouts
    assert world.lock.exists()


def test_an_old_format_lock_of_a_dead_drill_is_dropped(tmp_path: Path, monkeypatch: Any) -> None:
    world = World(tmp_path, monkeypatch)
    pid = _dead_pid()
    world.lock.write_text(f"pid {pid}, canary drill (PT-232), since {SINCE}\n")
    assert drill.drill("canary") == 0
    assert not world.lock.exists()
    assert not world.ships
    assert not world.checkouts
    assert f"{pid}" in world.log()
    assert "dead-drill" in world.log()
    assert "recorded nothing to put back" in world.log()
    assert world.skip_calls == 1


def test_a_failed_put_back_goes_red_and_keeps_the_lock(tmp_path: Path, monkeypatch: Any) -> None:
    world = World(tmp_path, monkeypatch)
    world.write_lock(_dead_pid())
    world.ship_error = RuntimeError("boom")
    assert drill.drill("canary") == 1
    assert [colour for colour, _ in world.issues] == ["red"]
    assert "dead-drill red" in world.log()
    assert world.lock.exists()
    assert world.skip_calls == 0


def test_a_hand_lock_is_left_alone(tmp_path: Path, monkeypatch: Any) -> None:
    world = World(tmp_path, monkeypatch)
    world.lock.write_text("staging a failure by hand (PT-999)\n")
    world.skip_reason = "the lock exists"
    assert drill.drill("canary") == 0
    assert "skipped" in world.log()
    assert world.lock.exists()
    assert not world.checkouts
    assert not world.ships


# Mid-week at noon UTC: the same Saturday's slot in every time zone (2026-12-26's here).
MONDAY = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
WEDNESDAY = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
WEEK = timedelta(days=7)


class Job:
    """The weekly job's world: STATE in tmp_path; `run`, the wake time and the report stubbed."""

    def __init__(self, tmp_path: Path, monkeypatch: Any, colours: list[str]) -> None:
        self.path = tmp_path / "drill-turn.json"
        self.log = tmp_path / "drill.log"
        self.colours = list(colours)
        self.ran: list[str] = []
        self.reports: list[str] = []
        self.report_answers: list[bool] = []  # then True
        self.woke: datetime | None = WEDNESDAY - 52 * WEEK
        monkeypatch.setattr(drill, "STATE", tmp_path)
        monkeypatch.setattr(drill, "run", self.run)
        monkeypatch.setattr(drill, "last_wake", lambda: self.woke)
        monkeypatch.setattr(drill, "report_no_drill", self.report)
        monkeypatch.setattr(drill, "issue", lambda *a: pytest.fail(f"a real issue: {a}"))

    def run(self, fault: str) -> str:
        self.ran.append(fault)
        return self.colours.pop(0)

    def report(self, detail: str) -> bool:
        self.reports.append(detail)
        return self.report_answers.pop(0) if self.report_answers else True

    def seed(self, **turn: str) -> None:
        self.path.write_text(json.dumps(turn) + "\n")

    def turn(self) -> dict[str, Any]:
        read: dict[str, Any] = json.loads(self.path.read_text())
        return read


def _weekly(tmp_path: Path, monkeypatch: Any, colours: list[str]) -> list[str]:
    """Run the weekly job once per colour, a week apart; the faults it ran."""
    job = Job(tmp_path, monkeypatch, colours)
    for week in range(len(colours)):
        drill.weekly(WEDNESDAY + week * WEEK)
    return job.ran


def test_the_weekly_job_takes_turns_with_the_platform_and_decoy_drills(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-295: an app drill, platform, decoy, and round again, the app drills alternating."""
    ran = _weekly(
        tmp_path, monkeypatch, ["green", "red", "green", "green", "green", "green", "green"]
    )
    assert ran == ["canary", "platform", "decoy", "refused", "platform", "decoy", "canary"]


def test_a_skipped_week_keeps_the_weekly_order(tmp_path: Path, monkeypatch: Any) -> None:
    """A skip, or a dead drill's failed put-back, ran nothing: the same drill's turn next week."""
    ran = _weekly(tmp_path, monkeypatch, ["green", "skipped", "dead-drill", "green", "green"])
    assert ran == ["canary", "platform", "platform", "platform", "decoy"]


def test_the_weekly_job_fails_only_on_a_red(tmp_path: Path, monkeypatch: Any) -> None:
    colours = ["green", "skipped", "red", "dead-drill"]
    Job(tmp_path, monkeypatch, colours)
    for week, (colour, code) in enumerate(zip(colours, (0, 0, 1, 1), strict=True)):
        assert drill.weekly(WEDNESDAY + week * WEEK) == code, colour


def test_a_platform_drill_skips_while_a_merge_to_main_is_in_flight(
    tmp_path: Path, monkeypatch: Any
) -> None:
    world = World(tmp_path, monkeypatch)
    world.skip_reason = None
    monkeypatch.setattr(drill, "merges_in_flight", lambda: [PR])
    assert drill.drill("platform") == 0
    assert f"skipped: merges to main in flight: {PR}" in world.log()
    assert not world.checkouts
    assert not world.ships


def test_a_week_that_ends_with_no_drill_is_reported_once(tmp_path: Path, monkeypatch: Any) -> None:
    """PT-385: a guard that holds all week would otherwise stop the drills quietly."""
    job = Job(tmp_path, monkeypatch, ["skipped"] * 4)
    job.seed(next="app", drilled="2026-12-19")
    drill.weekly(WEDNESDAY)
    assert not job.reports  # the week isn't over
    for later in (timedelta(0), 30 * MIN, timedelta(days=1)):
        drill.weekly(WEDNESDAY + WEEK + later)
    assert len(job.reports) == 1
    assert "2026-12-26" in job.reports[0]
    assert job.turn()["reported"] == "2026-12-26"
    drill.weekly(WEDNESDAY + 2 * WEEK)  # the next week ends with none too
    assert len(job.reports) == 2
    assert "2027-01-02" in job.reports[1]


def test_a_report_that_fails_is_tried_again_even_with_no_cluster(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: `reported` moves only once the issue was opened or commented on."""
    job = Job(tmp_path, monkeypatch, [])
    job.seed(next="app", drilled="2026-12-12")
    job.woke = None
    job.report_answers = [False]
    drill.weekly(WEDNESDAY)
    assert len(job.reports) == 1
    assert job.turn().get("reported") is None
    drill.weekly(WEDNESDAY + 30 * MIN)
    drill.weekly(WEDNESDAY + 60 * MIN)
    assert len(job.reports) == 2
    assert job.turn()["reported"] == "2026-12-19"
    assert not job.ran


def test_two_missed_saturdays_give_one_drill_and_one_report(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: the missed weeks aren't made up one by one."""
    job = Job(tmp_path, monkeypatch, ["green"])
    job.seed(next="app", drilled="2026-12-12")
    drill.weekly(WEDNESDAY)
    drill.weekly(WEDNESDAY + 30 * MIN)
    assert job.ran == ["canary"]
    assert len(job.reports) == 1
    assert "2026-12-19" in job.reports[0]
    assert job.turn()["drilled"] == "2026-12-26"
    assert job.turn()["reported"] == "2026-12-19"


def test_a_slot_missed_while_the_laptop_was_off_runs_once_at_the_next_chance(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: Saturday 10:00 passed with the laptop off; Monday's first start drills."""
    job = Job(tmp_path, monkeypatch, ["green"])
    job.seed(next="app", drilled="2026-12-19")
    assert drill.weekly(MONDAY) == 0
    assert drill.weekly(MONDAY + 30 * MIN) == 0
    assert job.ran == ["canary"]
    assert job.turn()["drilled"] == "2026-12-26"
    assert job.turn()["next"] == "platform"
    assert not job.reports


def test_a_drilled_slot_waits_for_the_next_saturday_at_ten(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: one drill a slot, and the next slot starts at 10:00:00 local, inclusive."""
    job = Job(tmp_path, monkeypatch, ["green"])
    job.seed(next="app", drilled="2026-12-26")
    saturday = datetime(2027, 1, 2, 10, 0).astimezone()
    for at in (WEDNESDAY, WEDNESDAY + timedelta(days=2), saturday - timedelta(seconds=1)):
        assert drill.weekly(at) == 0
    assert not job.ran
    drill.weekly(saturday)
    assert job.ran == ["canary"]
    assert job.turn()["drilled"] == "2027-01-02"


def test_nothing_runs_until_the_cluster_has_settled_after_a_boot(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: unsettled or unreachable is no attempt: no turn taken, no log, no RETRY wait."""
    job = Job(tmp_path, monkeypatch, ["green"])
    job.seed(next="platform", drilled="2026-12-19")
    woke = WEDNESDAY - 5 * MIN
    for seen in (woke, None):
        job.woke = seen
        assert drill.weekly(WEDNESDAY) == 0
    assert not job.ran
    assert job.turn()["next"] == "platform"
    assert not job.log.exists()
    job.woke = woke
    drill.weekly(woke + drill.WAKE_SETTLE)
    assert job.ran == ["platform"]


@pytest.mark.parametrize("colour", ["skipped", "dead-drill"])
def test_a_failed_attempt_is_retried_in_the_same_slot_after_retry(
    tmp_path: Path, monkeypatch: Any, colour: str
) -> None:
    """PT-385: not at every 30-minute start, and not only next week."""
    job = Job(tmp_path, monkeypatch, [colour, "green"])
    job.seed(next="app", drilled="2026-12-19")
    drill.weekly(WEDNESDAY)
    for early in (30 * MIN, drill.RETRY - timedelta(seconds=1)):
        assert drill.weekly(WEDNESDAY + early) == 0
    assert job.ran == ["canary"]
    drill.weekly(WEDNESDAY + drill.RETRY)
    assert job.ran == ["canary", "canary"]
    assert job.turn()["drilled"] == "2026-12-26"


def test_a_drill_that_cant_start_is_a_failed_attempt_not_a_crash_every_start(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: the guards' reads fail (servicemonitor down, say); the report made just before
    is kept, so the next start doesn't comment on the issue again."""
    job = Job(tmp_path, monkeypatch, ["green"])
    job.seed(next="app", drilled="2026-12-12")

    def run(fault: str) -> str:
        assert job.turn()["reported"] == "2026-12-19"  # saved before the drill
        raise OSError("connection refused")

    monkeypatch.setattr(drill, "run", run)
    assert drill.weekly(WEDNESDAY) == 0
    assert "connection refused" in job.turn()["why"]
    monkeypatch.setattr(drill, "run", job.run)
    assert drill.weekly(WEDNESDAY + 30 * MIN) == 0
    assert job.ran == []
    drill.weekly(WEDNESDAY + drill.RETRY)
    assert job.ran == ["canary"]
    assert len(job.reports) == 1


def test_with_no_record_the_latest_slot_is_owed_and_nothing_is_reported(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """PT-385: no turn file, or one from before it, says nothing about earlier weeks."""
    job = Job(tmp_path, monkeypatch, ["green", "green"])
    drill.weekly(WEDNESDAY)
    assert job.ran == ["canary"]
    job.path.write_text(json.dumps({"next": "platform", "skips": 2}) + "\n")
    drill.weekly(WEDNESDAY)
    assert job.ran == ["canary", "platform"]
    assert not job.reports


def test_a_slot_is_the_latest_saturday_at_ten_local_time() -> None:
    assert drill.slot(WEDNESDAY) == "2026-12-26"
    assert drill.slot(datetime(2027, 1, 2, 9, 59).astimezone()) == "2026-12-26"
    assert drill.slot(datetime(2027, 1, 2, 10, 0).astimezone()) == "2027-01-02"


def test_the_installed_job_starts_every_30_minutes(tmp_path: Path, monkeypatch: Any) -> None:
    """PT-385: a start only on Saturday 10:00 is lost when the laptop is off then."""
    (tmp_path / "Library/LaunchAgents").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(drill, "STATE", tmp_path)
    monkeypatch.setattr(drill.subprocess, "run", lambda *a, **k: None)  # no launchctl
    drill.install()
    plist = (tmp_path / f"Library/LaunchAgents/{drill.LABEL}.plist").read_text()
    assert "<string>weekly</string>" in plist
    assert "<key>StartInterval</key><integer>1800</integer>" in plist


def test_a_damaged_turn_file_starts_over_rather_than_stopping_the_job(
    tmp_path: Path, monkeypatch: Any
) -> None:
    for text in ('{"next": "plat', "[]"):
        (tmp_path / "drill-turn.json").write_text(text)
        assert _weekly(tmp_path, monkeypatch, ["green"]) == ["canary"]
        assert json.loads((tmp_path / "drill-turn.json").read_text())["next"] == "platform"
