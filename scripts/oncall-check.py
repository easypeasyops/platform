#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# ///
"""Start the on-call agent only for a new problem that outlasts a laptop wake (PT-227).

    scripts/oncall-check.py              # one check: what launchd runs every 5 minutes
    scripts/oncall-check.py --dry-run    # print the claude command it would run; saves nothing
    scripts/oncall-check.py install      # (re)install the launchd job; idempotent

No model runs here. Each check reads servicemonitor's /api/problems (PT-226) and keeps what
it saw in STATE/state.json. It starts headless Claude (scripts/oncall/) only for a problem
id it hasn't handled that has lasted SETTLE since the later of its first sighting and the
last wake: a wake restarts pods, makes rule groups miss evaluations and runs late CronJobs
(PT-212, PT-68, PT-50, PT-104), and those clear within minutes.

The last wake is the later of macOS's (sysctl kern.waketime: the Docker VM and the kind node
sleep with the Mac) and the node's Ready transition (a cluster created or restarted). The
node's Ready condition doesn't move on a Mac wake (seen 2026-12-11), so it can't be the
only sign.

servicemonitor unreachable, and PT-14's watchdog file going stale, are problems of their
own. No kind node (the cluster is down) is not: the check skips. One run at a time: the
check waits for its Claude run, and launchd doesn't start a job that is still running.
STATE/paused stops it from starting Claude (it still logs what it would start).

After a run it posts the run's ticket and PR links to Slack (PT-230), and nothing else the
run said: no logs. SLACK=0 skips the post, and the brief tells the run to say so in its
ticket.
"""

import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ONCALL = ROOT / "scripts/oncall"
STATE = Path(os.environ.get("ONCALL_STATE", Path.home() / ".local/state/easypeasyops-oncall"))
PROBLEMS_URL = "http://servicemonitor.localhost:8090/api/problems"
CONTEXT = "kind-shortly"
SETTLE = timedelta(minutes=15)
RUN_TIMEOUT = timedelta(minutes=30)
# PT-14's laptop watcher state (RUNBOOK, "When alerting itself is down"): `alarm` is its own
# verdict, which already allows for sleep and a stopped cluster; `checked` goes stale when the
# receiver itself has stopped.
WATCHDOG = Path(
    os.environ.get("ONCALL_WATCHDOG", Path.home() / ".local/state/easypeasyops/watchdog.json")
)
WATCHDOG_STALE = timedelta(minutes=5)
LABEL = "com.easypeasyops.oncall-check"
MONITOR_UNREACHABLE, MONITOR_DEGRADED = "servicemonitor-unreachable", "servicemonitor-degraded"
INTERVAL_SECONDS = 300
SLACK_KEYCHAIN = "easypeasyops-slack-bot-token"  # SLACK_KEYCHAIN_SERVICE, scripts/lib/slack.sh
JIRA_BROWSE = "https://consultingcem.atlassian.net/browse/"

Problem = dict[str, Any]


def now() -> datetime:
    return datetime.now(UTC)


def parse_time(text: str) -> datetime:
    text = text.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return datetime.fromtimestamp(float(text), UTC)
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def local(t: datetime) -> str:
    return t.astimezone().isoformat(timespec="seconds")


# --- what the laptop and the cluster say ---------------------------------------------------


def mac_wake() -> datetime | None:
    """sysctl kern.waketime: '{ sec = 1797044403, usec = 790925 } Fri Dec 11 19:00:03 2026'."""
    # By path: launchd's PATH has no /usr/sbin (the first installed run failed without it).
    out = subprocess.run(
        ["/usr/sbin/sysctl", "-n", "kern.waketime"], capture_output=True, text=True
    )
    found = re.search(r"sec = (\d+)", out.stdout)
    return datetime.fromtimestamp(int(found[1]), UTC) if found and found[1] != "0" else None


def node_ready_since() -> datetime | None:
    """The kind node's Ready transition; None when there is no cluster to ask."""
    out = subprocess.run(
        ["kubectl", "--context", CONTEXT, "get", "nodes", "--request-timeout=10s", "-o",
         "jsonpath={.items[0].status.conditions[?(@.type=='Ready')].lastTransitionTime}"],
        capture_output=True, text=True,
    )  # fmt: skip
    return parse_time(out.stdout) if out.returncode == 0 and out.stdout.strip() else None


def fetch_problems() -> list[Problem]:
    """servicemonitor's list, or one problem saying why it couldn't be read."""
    try:
        with urllib.request.urlopen(PROBLEMS_URL, timeout=10) as response:
            body = json.load(response)
        if not isinstance(body, list) or not all(isinstance(p, dict) and "id" in p for p in body):
            raise ValueError(f"not a list of problems: {str(body)[:200]}")
        return body
    except urllib.error.HTTPError as error:  # 503: a source didn't answer (README, /api/problems)
        with error:
            detail = error.read().decode(errors="replace")[:300]
        return [monitor_problem(MONITOR_DEGRADED, f"GET {PROBLEMS_URL}: {error}: {detail}")]
    except Exception as error:  # an unreachable monitor is itself the problem
        return [monitor_problem(MONITOR_UNREACHABLE, f"GET {PROBLEMS_URL}: {error}")]


def watchdog_problems(at: datetime, path: Path | None = None) -> list[Problem]:
    """PT-14: alerting not alive, or its watcher stopped, is a problem once the file exists."""
    path = path or WATCHDOG
    if not path.exists():
        return []
    try:
        state = json.loads(path.read_text())
        checked = parse_time(state["checked"])
    except (ValueError, KeyError, TypeError) as error:
        return [monitor_problem("watchdog-unreadable", f"{path}: {error}")]
    if at - checked > WATCHDOG_STALE:
        detail = f"last check {local(checked)} ({path})"
        return [monitor_problem("watchdog-receiver-stopped", detail)]
    if state.get("alarm"):
        last = state.get("last_ping") or "never"
        return [monitor_problem("alerting-not-alive", f"last Watchdog ping {last} ({path})")]
    return []


def monitor_problem(problem_id: str, detail: str) -> Problem:
    return {"id": problem_id, "kind": "monitor", "namespace": "monitoring", "name": problem_id,
            "severity": "critical", "detail": detail}  # fmt: skip


# --- the decision: pure, so the tests drive it with a fake clock ---------------------------


def decide(
    state: dict[str, Any], current: list[Problem], at: datetime, wake: datetime | None
) -> tuple[dict[str, Any], Problem | None, list[str]]:
    """The next state, the problem to start a run for (or None), and what waits.

    A resolved problem is forgotten, so if it comes back it is new again.
    """
    seen: dict[str, Any] = state.get("problems", {})
    handled = set(state.get("handled", []))
    problems = {}
    for problem in current:
        pid = problem["id"]
        first = seen.get(pid, {}).get("first_seen", at.isoformat())
        problems[pid] = {"first_seen": first, "entry": problem}
    handled &= problems.keys()

    def settled_at(pid: str) -> datetime:
        first = parse_time(problems[pid]["first_seen"])
        return max(first, wake or first) + SETTLE

    waiting = sorted((p for p in problems if p not in handled), key=settled_at)
    ready = [p for p in waiting if settled_at(p) <= at]
    start = problems[ready[0]]["entry"] if ready else None
    new_state = {"problems": problems, "handled": sorted(handled), "last_check": at.isoformat()}
    notes = [f"{p} settles {local(settled_at(p))}" for p in waiting if p not in ready]
    notes += [f"{p} waits for the run before it" for p in ready[1:]]
    return new_state, start, notes


# --- starting Claude ------------------------------------------------------------------------


def allowed_tools() -> list[str]:
    lines = (ONCALL / "allowed-tools.txt").read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def claude_command() -> list[str]:
    """Headless, with exactly the tools in allowed-tools.txt (code.claude.com/docs: headless,
    permissions, cli-reference). --tools limits the built-in tools; dontAsk and
    --permission-prompts none refuse any other call without a prompt; --setting-sources
    project leaves out the allow rules in ~/.claude settings, which would add to the list.
    """
    return [
        "claude", "-p", "Handle the on-call problem in the brief on stdin.",
        "--agent", "platform-devops-engineer",
        "--tools", "Read,Grep,Glob,Bash",
        "--allowedTools", ",".join(allowed_tools()),
        "--permission-mode", "dontAsk",
        "--permission-prompts", "none",
        "--setting-sources", "project",
        "--output-format", "json",
    ]  # fmt: skip


def prompt(problem: Problem) -> str:
    allowlist = ONCALL / "allowlist.yaml"
    mode = (
        f"The allowlist exists: {allowlist.relative_to(ROOT)}. Follow it."
        if allowlist.exists()
        else "There is no allowlist yet: diagnose read only and file or update a PT ticket,"
        " nothing else."
    )
    slack = (
        "Slack is on: after you answer, the check posts your ticket and PR links to"
        ' #platform-alerts. The ticket says "Slack: the on-call check posts after this run".'
        if slack_on()
        else "Slack is off (SLACK=0): nothing is posted. The ticket says"
        ' "Slack: skipped (SLACK=0)".'
    )
    return (
        (ONCALL / "brief.md").read_text()
        + f"\n## This run\n\n{mode}\n\n{slack}\n\nThe problem, as the check saw it:\n\n```json\n"
        + json.dumps(problem, indent=2)
        + "\n```\n"
    )


def run_claude(problem: Problem, at: datetime, dry_run: bool) -> str:
    command = claude_command()
    text = prompt(problem)
    if dry_run:
        print("would run, from", ROOT, "with KUBECONFIG=~/.kube/agent.yaml, the prompt on stdin:")
        print(shlex.join(command))
        print("--- prompt ---")
        print(text)
        return f"would start for {problem['id']} (command above)"
    runs = STATE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    out = runs / f"{at.astimezone():%Y%m%dT%H%M%S}-{problem['id'][:40]}.json"
    env = os.environ | {"KUBECONFIG": str(Path.home() / ".kube/agent.yaml")}
    try:
        with out.open("w") as log:
            done = subprocess.run(command, input=text, stdout=log, stderr=subprocess.STDOUT,
                                  text=True, cwd=ROOT, env=env,
                                  timeout=RUN_TIMEOUT.total_seconds())  # fmt: skip
        ended = f"run ended, exit {done.returncode}, {out}"
    except subprocess.TimeoutExpired:
        ended = f"run killed after {RUN_TIMEOUT}, {out}"
    return f"{ended}; {post_to_slack(slack_text(problem, run_answer(out)))}"


# --- the run's Slack post (PT-230) -------------------------------------------------------------


def slack_on() -> bool:
    return os.environ.get("SLACK") != "0"


def run_answer(out: Path) -> str:
    """The run's answer: `result` in claude's JSON output (stderr may share the file)."""
    for line in reversed(out.read_text(errors="replace").splitlines()):
        try:
            body = json.loads(line)
        except ValueError:
            continue
        if isinstance(body, dict) and isinstance(body.get("result"), str):
            return str(body["result"])
    return ""


def slack_text(problem: Problem, answer: str) -> str:
    """Links and names only, from the brief's fixed last lines; never the answer's prose."""
    where = f"{problem.get('name', problem['id'])} in {problem.get('namespace', '?')}"
    ticket = re.search(r"^ticket: (PT-\d+) (filed|commented)\s*$", answer, re.M)
    if not ticket:
        return f"On-call agent: {where} ({problem['id']}): no ticket; its run log is on the laptop."
    pr = re.search(r"^pr: (https://github\.com/easypeasyops/[\w.-]+/pull/\d+)\s*$", answer, re.M)
    cls = re.search(r"^class: (alone|propose|ignore)\s*$", answer, re.M)
    return (
        f"On-call agent: {where}: {ticket[2]} {JIRA_BROWSE}{ticket[1]}"
        f", PR {pr[1] if pr else 'none'}, class {cls[1] if cls else 'unknown'}"
    )


def post_to_slack(text: str) -> str:
    """Through scripts/ci-slack.sh, the token from Keychain in its environment. A post that
    fails is logged, never fatal."""
    if not slack_on():
        return "Slack skipped (SLACK=0)"
    token = subprocess.run(
        ["security", "find-generic-password", "-s", SLACK_KEYCHAIN, "-w"],
        capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    if not token:
        return f"Slack not posted: no token in Keychain ({SLACK_KEYCHAIN})"
    done = subprocess.run([str(ROOT / "scripts/ci-slack.sh"), text], capture_output=True,
                          text=True, env=os.environ | {"SLACK_BOT_TOKEN": token})  # fmt: skip
    said = (done.stdout + done.stderr).strip().splitlines()
    return f"Slack: {said[-1] if said else f'exit {done.returncode}'}"


# --- one check -------------------------------------------------------------------------------


def check(
    at: datetime,
    *,
    dry_run: bool = False,
    wake: Callable[[], datetime | None] = mac_wake,
    node: Callable[[], datetime | None] = node_ready_since,
    problems: Callable[[], list[Problem]] = fetch_problems,
    start: Callable[[Problem, datetime, bool], str] = run_claude,
) -> str:
    """One check; returns its log line."""
    ready_since = node()
    if ready_since is None:
        return "no cluster (kind node not reachable): skipped"
    wakes = [t for t in (wake(), ready_since) if t]
    last_wake = max(wakes) if wakes else None
    path = STATE / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    current = problems() + watchdog_problems(at)
    if any(p["id"] in (MONITOR_UNREACHABLE, MONITOR_DEGRADED) for p in current):
        # The list couldn't be read: what it last said still stands, so a servicemonitor
        # restart doesn't make known problems resolve and come back as new.
        known = {p["id"] for p in current}
        current += [
            seen["entry"]
            for pid, seen in state.get("problems", {}).items()
            if pid not in known and pid not in (MONITOR_UNREACHABLE, MONITOR_DEGRADED)
        ]
    new_state, chosen, notes = decide(state, current, at, last_wake)
    line = f"problems={len(current)} wake={local(last_wake) if last_wake else '-'}"
    if notes:
        line += " waiting: " + "; ".join(notes)
    if dry_run:  # writes nothing, and ignores the pause: it shows what would start
        return f"{line} | dry run, {start(chosen, at, True) if chosen else 'nothing to start'}"
    if chosen is not None and (STATE / "paused").exists():
        save(new_state)
        return f"{line} | paused: would start for {chosen['id']}"
    if chosen is not None:  # handled before the run: a crashed run isn't retried every 5 min
        new_state["handled"] = sorted({*new_state["handled"], chosen["id"]})
    save(new_state)
    if chosen is None:
        return line
    return f"{line} | started for {chosen['id']}: {start(chosen, at, False)}"


def save(state: dict[str, Any]) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATE / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(STATE / "state.json")


# --- install ---------------------------------------------------------------------------------


def plist() -> str:
    path = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:" + str(Path.home() / ".local/bin")
    slack = "" if slack_on() else "<key>SLACK</key><string>0</string>"  # SLACK=0 ... install
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>{Path(__file__).resolve()}</string></array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>StartInterval</key><integer>{INTERVAL_SECONDS}</integer>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string>{slack}</dict>
  <key>StandardOutPath</key><string>{STATE / "launchd.log"}</string>
  <key>StandardErrorPath</key><string>{STATE / "launchd.log"}</string>
</dict>
</plist>
"""


def install() -> None:
    """Write the job and (re)load it. The first install leaves it paused (PT-229 adds brakes)."""
    target = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
    STATE.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        (STATE / "paused").write_text("paused at install; rm this file to let it start Claude\n")
    target.write_text(plist())
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
    paused = "paused" if (STATE / "paused").exists() else "NOT paused"
    print(f"installed {target}: every {INTERVAL_SECONDS}s, {paused}; log {STATE / 'check.log'}")


def main() -> None:
    args = sys.argv[1:]
    if args == ["install"]:
        install()
        return
    if args not in ([], ["--dry-run"]):
        sys.exit(__doc__)
    at = now()
    line = check(at, dry_run=args == ["--dry-run"])
    print(line)
    if args:
        return
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "check.log").open("a") as log:
        log.write(f"{local(at)} {line}\n")


if __name__ == "__main__":
    main()
