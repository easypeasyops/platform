#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Start the on-call agent only for a new problem that outlasts a laptop wake (PT-227).

    scripts/oncall-check.py              # one check: what launchd runs every 5 minutes
    scripts/oncall-check.py --dry-run    # print the claude command it would run; saves nothing
    scripts/oncall-check.py install      # (re)install the launchd job; idempotent
    scripts/oncall-check.py pause [why]  # stop starting runs (PT-229); checks go on
    scripts/oncall-check.py unpause

No model decides anything here; the only model run of its own is PT-252's ticket close, with
only the two Jira tools (close_ticket). Each check reads servicemonitor's /api/problems
(PT-226) and keeps what it saw in STATE/state.json. It starts headless Claude
(scripts/oncall/) only for a problem id it hasn't handled that has lasted its settle time
(SETTLE, or an alert's own `settle` in scripts/oncall/allowlist.yaml, or CRONJOB_SETTLE for
servicemonitor's CronJob problems) since the later of its first sighting and the last wake: a
wake restarts pods, makes rule groups miss evaluations and runs late CronJobs (PT-212, PT-68,
PT-50, PT-104), and those clear within minutes. A run missed while the laptop slept clears
only at the CronJob's next run, an hour or two after the wake (PT-264).

The last wake is the later of macOS's (sysctl kern.waketime, or kern.boottime after a
restart: the Docker VM and the kind node sleep with the Mac) and the node's Ready transition
(a cluster created or restarted). The node's Ready condition doesn't move on a Mac wake
(seen 2026-12-11), nor on a Mac restart (2026-12-12), so it can't be the only sign.

servicemonitor unreachable, and PT-14's watchdog file going stale, are problems of their
own. No kind node (the cluster is down) is not: the check skips. One run at a time: the
check waits for its Claude run, and launchd doesn't start a job that is still running.
STATE/paused stops it from starting Claude (it still logs what it would start).

After a run it posts the run's ticket and PR links to Slack (PT-230), and nothing else the
run said: no logs. SLACK=0 skips the post, and the brief tells the run to say so in its
ticket.

Brakes (PT-229): the agent's PRs are those on an `oncall/` branch, each tied to the problem
whose run opened it. A run may open one (alone) only with the allowlist in place, no agent
PR open, fewer than 3 agent PRs in 24 hours, no reverted fix for its problem, and an alert
the allowlist says is `alone` (its `alone_if` matching the alert's labels, PT-323);
otherwise it only tickets. The check, not the agent, turns on a PR's auto-merge, and holds
(auto-merge off, PT-324; pauses, posts to Slack) one that changes a path on the allowlist's
`never` lists, is a second one open, is over the limit, or changes a path outside its
problem's actions' `writes` (PT-323). FIX_CHECK after
an agent PR merged, if its problem is still listed, the check reverts it, pauses and posts
to Slack; that problem is never fixed alone again. If it isn't listed, the fix cleared it:
the check closes the ticket in the PR's title (`oncall: PT-<n>: ...`) with the evidence,
once, through a run with only the Jira comment and transition tools (PT-252).

An app's problem (PT-231): a problem in an app's namespace (apps/<app>/envs/<env>.yaml, its
values in a repo of the org other than this one), or an Argo CD alert on its Application,
gives its run the `app:` rules of allowed-tools.txt for that repo only: find, open, comment
on or reopen one issue there, read its PRs (PT-242), no PR of its own. The check keeps the
issue the run names, and closes it once its problem has left /api/problems.

The ticket's label (PT-384): the check, not the agent, writes `drill` in the brief for a
problem a running drill caused (ticket_label), else `incident`.
"""

import contextlib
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
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
ONCALL = ROOT / "scripts/oncall"
PREFIX = yaml.safe_load((ROOT / "platform.yaml").read_text())["prefix"]  # PT-278
STATE = Path(os.environ.get("ONCALL_STATE", Path.home() / f".local/state/{PREFIX}-oncall"))
PROBLEMS_URL = "http://servicemonitor.localhost:8090/api/problems"
CONTEXT = "kind-shortly"
SETTLE = timedelta(minutes=15)
CRONJOB_SETTLE = timedelta(minutes=120)  # PT-264; CronJobRunMissed's `settle` in the allowlist
RUN_TIMEOUT = timedelta(minutes=30)
# PT-14's laptop watcher state (RUNBOOK, "When alerting itself is down"): `alarm` is its own
# verdict, which already allows for sleep and a stopped cluster; `checked` goes stale when the
# receiver itself has stopped.
WATCHDOG = Path(
    os.environ.get("ONCALL_WATCHDOG", Path.home() / f".local/state/{PREFIX}/watchdog.json")
)
WATCHDOG_STALE = timedelta(minutes=5)
LABEL = f"com.{PREFIX}.oncall-check"
MONITOR_UNREACHABLE, MONITOR_DEGRADED = "servicemonitor-unreachable", "servicemonitor-degraded"
INTERVAL_SECONDS = 300
SLACK_KEYCHAIN = f"{PREFIX}-slack-bot-token"  # SLACK_KEYCHAIN_SERVICE, scripts/lib/slack.sh
# The Atlassian site and cloudId (PT-274), the owner (PT-277) and the GitHub org (PT-279)
# come from platform.yaml.
PLATFORM = yaml.safe_load((ROOT / "platform.yaml").read_text())
ATLASSIAN = PLATFORM["atlassian"]
OWNER = PLATFORM["owner"]
JIRA_BROWSE = f"https://{ATLASSIAN['site']}/browse/"
ORG = PLATFORM["github"]["org"]
# PT-229's brakes
REPO = f"{ORG}/{PLATFORM['github']['repo']}"
AGENT_BRANCH = "oncall/"  # PT-230's prefix for the agent's PRs
PR_LIMIT, PR_WINDOW = 3, timedelta(hours=24)
FIX_CHECK = timedelta(minutes=15)
# PT-252: the check closes the ticket of a fix it confirmed, through a short run with only
# these two tools: the Atlassian connector the agent's runs use, so no new secret.
JIRA_CLOUD = ATLASSIAN["cloudId"]
JIRA_TOOLS = ("mcp__claude_ai_Atlassian_MCP__addOrEditJiraIssueComment",
              "mcp__claude_ai_Atlassian_MCP__transitionJiraIssue")  # fmt: skip
TICKET_TIMEOUT = timedelta(minutes=5)
# PT-384: the faults of scripts/oncall-drill.py that break staging, and where. Its `slack`
# fault isn't one: its alert (in `monitoring`) reads the same as a real failed send.
DRILL_FAULTS = ("refused", "canary", "platform", "decoy")
DRILL_PLACE = "oncall-drill-staging"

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
    """The later of the Mac's last wake and its boot: a boot restarts the cluster too.

    sysctl prints '{ sec = 1797044403, usec = 790925 } Fri Dec 11 19:00:03 2026' for each;
    kern.waketime is 'sec = 0' until the Mac first sleeps after a boot (seen 2026-12-12).
    """
    # By path: launchd's PATH has no /usr/sbin (the first installed run failed without it).
    out = subprocess.run(
        ["/usr/sbin/sysctl", "-n", "kern.waketime", "kern.boottime"],
        capture_output=True, text=True,
    )  # fmt: skip
    times = [int(sec) for sec in re.findall(r"sec = (\d+),", out.stdout) if sec != "0"]
    return datetime.fromtimestamp(max(times), UTC) if times else None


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


def load_allowlist() -> tuple[dict[str, Any] | None, str | None]:
    """The parsed allowlist, or why it can't be read (PT-333): every read goes through here,
    so a broken file makes a run ticket-only instead of crashing the check."""
    allowlist = ONCALL / "allowlist.yaml"
    if not allowlist.exists():
        return None, "There is no allowlist yet"
    try:
        listed = yaml.safe_load(allowlist.read_text())
    except yaml.YAMLError as error:
        return None, f"The allowlist can't be read ({' '.join(str(error).split())[:100]})"
    if not (isinstance(listed, dict) and isinstance(listed.get("alerts"), dict)
            and isinstance(listed.get("actions"), dict)):  # fmt: skip
        return None, "The allowlist can't be read (no alerts and actions maps)"
    return listed, None


def settle(problem: Problem) -> timedelta:
    """How long a problem waits for a run: its alert's `settle` minutes in the allowlist,
    CRONJOB_SETTLE for a CronJob, else SETTLE. ArgoCDSyncFailed clears about 15 minutes after a
    failed sync (PT-243); a CronJob's missed run, at its next run (PT-264)."""
    if problem.get("kind") == "CronJob":
        return CRONJOB_SETTLE
    listed, _ = load_allowlist()
    if problem.get("kind") == "alert" and listed:
        entry = listed["alerts"].get(problem.get("name")) or {}
        if "settle" in entry:
            return timedelta(minutes=entry["settle"])
    return SETTLE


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
        return max(first, wake or first) + settle(problems[pid]["entry"])

    waiting = sorted((p for p in problems if p not in handled), key=settled_at)
    ready = [p for p in waiting if settled_at(p) <= at]
    start = problems[ready[0]]["entry"] if ready else None
    new_state = {"problems": problems, "handled": sorted(handled), "last_check": at.isoformat()}
    notes = [f"{p} settles {local(settled_at(p))}" for p in waiting if p not in ready]
    notes += [f"{p} waits for the run before it" for p in ready[1:]]
    return new_state, start, notes


# --- an app's repo (PT-231) -----------------------------------------------------------------


def app_repo(namespace: str | None) -> str | None:
    """The repo in the org of the app whose environment is `namespace` (`<app>-<env>`, from
    apps/<app>/envs/<env>.yaml's values.repoURL), or None: not an app's, or its values live
    here or outside the org."""
    for env_file in sorted((ROOT / "apps").glob("*/envs/*.yaml")):
        text = env_file.read_text()
        app, env = re.search(r"^app: *(\S+)", text, re.M), re.search(r"^env: *(\S+)", text, re.M)
        if not (app and env and f"{app[1]}-{env[1]}" == namespace):
            continue
        url = re.search(r"^ +repoURL: *https://github\.com/([\w.-]+/[\w.-]+?)(\.git)?$", text, re.M)
        repo = url[1] if url else None
        return repo if repo and repo.startswith(f"{ORG}/") and repo != REPO else None
    return None


def problem_repo(problem: Problem) -> str | None:
    """`app_repo` of the problem's namespace, or, for an Argo CD alert, which has none, of
    its Application (`application`, from servicemonitor 0.16.0 on; absent before: PT-242)."""
    return app_repo(problem.get("namespace") or problem.get("application"))


# --- starting Claude ------------------------------------------------------------------------


def allowed_tools(alone: bool = False, repo: str | None = None) -> list[str]:
    """The rules in allowed-tools.txt; those marked `alone:` only for a run that may fix alone,
    those marked `app:` only for an app's problem (problem_repo), with its repo for {repo}; and
    this repo, from platform.yaml, for {platform}."""
    tools = []
    for line in (ONCALL / "allowed-tools.txt").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("alone:"):
            if alone:
                tools.append(line.removeprefix("alone:").strip().replace("{platform}", REPO))
        elif line.startswith("app:"):
            if repo:
                tools.append(line.removeprefix("app:").strip().replace("{repo}", repo))
        else:
            tools.append(line)
    return tools


def claude_command(alone: bool = False, repo: str | None = None) -> list[str]:
    """Headless, with exactly the tools in allowed-tools.txt (code.claude.com/docs: headless,
    permissions, cli-reference). --tools limits the built-in tools; dontAsk and
    --permission-prompts none refuse any other call without a prompt; --setting-sources
    project leaves out the allow rules in ~/.claude settings, which would add to the list.
    --settings adds PT-231's guard: a `gh issue` or `gh pr` read reaches only ONCALL_APP_REPO,
    a curl is only `curl -s <url>`, and a git log/show has no --output (PT-242).
    """
    guard = {"type": "command", "command": str(ONCALL / "gh-issue-guard.py")}
    hooks = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [guard]}]}}
    return [
        "claude", "-p", "Handle the on-call problem in the brief on stdin.",
        "--agent", "platform-devops-engineer",
        "--tools", "Read,Grep,Glob,Bash",
        "--allowedTools", ",".join(allowed_tools(alone, repo)),
        "--permission-mode", "dontAsk",
        "--permission-prompts", "none",
        "--setting-sources", "project",
        "--settings", json.dumps(hooks),
        "--output-format", "json",
    ]  # fmt: skip


def ticket_label(problem: Problem) -> str:
    """PT-384: `drill` for a problem in the namespace (or Argo CD Application) a running drill
    broke, by the drill's own lock; `incident` for any other, and whenever the lock is missing,
    can't be read or is left by a drill that died (its pid gone, or now another program's)."""
    if (problem.get("namespace") or problem.get("application")) != DRILL_PLACE:
        return "incident"
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        lock = json.loads((STATE / "drill.lock").read_text())
        ps = subprocess.run(["/bin/ps", "-ww", "-p", str(int(lock["pid"])), "-o", "command="],
                            capture_output=True, text=True)  # fmt: skip
        if lock["fault"] in DRILL_FAULTS and "oncall-drill.py" in ps.stdout:
            return "drill"
    return "incident"


def prompt(problem: Problem, only_ticket: str | None = None) -> str:
    allowlist = ONCALL / "allowlist.yaml"
    only_ticket = only_ticket or alone(problem)[0]  # the class decides, never the agent (PT-323)
    mode = (
        f"{only_ticket}: diagnose read only and file or update a PT ticket, nothing else."
        if only_ticket
        else f"The allowlist exists: {allowlist.relative_to(ROOT)}. Follow it. You may fix"
        f' alone, with {" or ".join(alone(problem)[1])}: one PR, as "A fix alone" says.'
    )
    slack = (
        "Slack is on: after you answer, the check posts your ticket and PR links to"
        ' #platform-alerts. The ticket says "Slack: the on-call check posts after this run".'
        if slack_on()
        else "Slack is off (SLACK=0): nothing is posted. The ticket says"
        ' "Slack: skipped (SLACK=0)".'
    )
    repo = problem_repo(problem)
    where = (
        f"{problem['namespace']} is an app's namespace"
        if problem.get("namespace")
        else f"Argo CD Application {problem.get('application')} is an app's environment"
    )
    app = (
        f"{where}; the app's repo is {repo}. If the cause"
        ' is in that repo, open or update its issue there, as "Platform or app" says.'
        if repo
        else f"This problem is no app's in the {ORG} org: the platform's, PT only."
    )
    return (
        (ONCALL / "brief.md").read_text().replace("{label}", ticket_label(problem))
        + f"\n## This run\n\n{mode}\n\n{slack}\n\n{app}\n\n"
        + f"Jira: project {ATLASSIAN['project']}, cloudId {JIRA_CLOUD}.\n\n"
        + f"The owner: {OWNER['name']}, Jira accountId {OWNER['jiraAccountId']}.\n\n"
        + f"The platform's repo: {REPO}.\n\n"
        + "The problem, as the check saw it:\n\n```json\n"
        + json.dumps(problem, indent=2)
        + "\n```\n"
    )


def refresh_kubeconfig() -> str:
    """Rewrite ~/.kube/agent.yaml from the live kind context before a run: it holds the API
    server's host port, which Docker Desktop can move on a restart (2026-12-12: 60567 became
    51334 and the run's every kubectl was refused). Reads the cluster only; '' when fine."""
    done = subprocess.run([str(ROOT / "scripts/agent-kubeconfig.sh")], capture_output=True,
                          text=True, timeout=60)  # fmt: skip
    return "" if done.returncode == 0 else f"agent kubeconfig not refreshed: {done.stderr[-200:]}"


def run_claude(
    problem: Problem, at: datetime, dry_run: bool, only_ticket: str | None
) -> tuple[str, str]:
    """Run Claude for the problem; its log line and its answer."""
    command = claude_command(alone=not only_ticket, repo=problem_repo(problem))
    text = prompt(problem, only_ticket)
    if dry_run:
        print("would run, from", ROOT, "with KUBECONFIG=~/.kube/agent.yaml, the prompt on stdin:")
        print(shlex.join(command))
        print("--- prompt ---")
        print(text)
        return f"would start for {problem['id']} (command above)", ""
    kubeconfig = refresh_kubeconfig()  # the run goes on: its kubectl says what failed
    runs = STATE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    out = runs / f"{at.astimezone():%Y%m%dT%H%M%S}-{problem['id'][:40]}.json"
    env = os.environ | {"KUBECONFIG": str(Path.home() / ".kube/agent.yaml"),
                        "ONCALL_APP_REPO": problem_repo(problem) or "",
                        "ONCALL_PLATFORM_REPO": REPO}  # fmt: skip
    try:
        with out.open("w") as log:
            done = subprocess.run(command, input=text, stdout=log, stderr=subprocess.STDOUT,
                                  text=True, cwd=ROOT, env=env,
                                  timeout=RUN_TIMEOUT.total_seconds())  # fmt: skip
        ended = f"run ended, exit {done.returncode}, {out}"
    except subprocess.TimeoutExpired:
        ended = f"run killed after {RUN_TIMEOUT}, {out}"
    answer = run_answer(out)
    ended = f"{kubeconfig}; {ended}" if kubeconfig else ended
    return f"{ended}; {post_to_slack(slack_text(problem, answer))}", answer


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
    # An Argo CD alert has no namespace but its Application (PT-242, PT-244); neither: no "in"
    place = problem.get("namespace") or problem.get("application")
    where = f"{problem.get('name', problem['id'])}" + (f" in {place}" if place else "")
    _, why = load_allowlist()  # PT-333: a broken allowlist is named; a missing one isn't
    broken = f" {why}." if why and "can't be read" in why else ""
    ticket = re.search(r"^ticket: (PT-\d+) (filed|commented)\s*$", answer, re.M)
    if not ticket:
        return (f"On-call agent: {where} ({problem['id']}): no ticket; its run log is on the"
                f" laptop.{broken}")  # fmt: skip
    pr = re.search(rf"^pr: (https://github\.com/{ORG}/[\w.-]+/pull/\d+)\s*$", answer, re.M)
    cls = re.search(r"^class: (alone|propose|ignore)\s*$", answer, re.M)
    issue = app_issue(problem, answer)
    return (
        f"On-call agent: {where}: {ticket[2]} {JIRA_BROWSE}{ticket[1]}"
        f", PR {pr[1] if pr else 'none'}, class {cls[1] if cls else 'unknown'}"
        + (f", app issue {issue}" if issue else "")
        + (f".{broken}" if broken else "")
    )


def app_issue(problem: Problem, answer: str) -> str | None:
    """The `issue:` line's URL, only when it is in the problem's app's repo."""
    found = re.search(
        r"^issue: (https://github\.com/([\w.-]+/[\w.-]+)/issues/\d+)\s*$", answer, re.M
    )
    repo = problem_repo(problem)
    return found[1] if found and repo and found[2] == repo else None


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


# --- brakes (PT-229) --------------------------------------------------------------------------


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


class GitHub:
    """The agent's PRs (an `oncall/` branch), and what the check does to them, as the laptop's
    gh user."""

    def agent_prs(self) -> list[dict[str, Any]]:
        fields = "number,id,url,title,headRefName,createdAt,mergedAt,state,autoMergeRequest"
        prs = []
        for pr in json.loads(gh("pr", "list", "--repo", REPO, "--state", "all", "--limit",
                                "50", "--json", fields)):  # fmt: skip
            if not pr["headRefName"].startswith(AGENT_BRANCH):
                continue
            files = []
            if pr["state"] == "OPEN":
                view = gh("pr", "view", str(pr["number"]), "--repo", REPO, "--json", "files")
                files = [f["path"] for f in json.loads(view)["files"]]
            prs.append({"number": pr["number"], "id": pr["id"], "url": pr["url"],
                        "title": pr["title"], "state": pr["state"], "created": pr["createdAt"],
                        "merged": pr["mergedAt"],
                        "auto_merge": bool(pr["autoMergeRequest"]), "files": files})  # fmt: skip
        return prs

    def auto_merge(self, pr: dict[str, Any]) -> None:
        gh("pr", "merge", str(pr["number"]), "--repo", REPO, "--squash", "--auto")

    def disable_auto_merge(self, pr: dict[str, Any]) -> None:
        gh("pr", "merge", str(pr["number"]), "--repo", REPO, "--disable-auto")

    def revert(self, pr: dict[str, Any], why: str) -> str:
        """GitHub's own revert PR (no local checkout), squash auto-merged; its URL."""
        query = ("mutation($id: ID!, $body: String!) { revertPullRequest(input: "
                 "{pullRequestId: $id, body: $body}) { revertPullRequest { url } } }")  # fmt: skip
        jq = ".data.revertPullRequest.revertPullRequest.url"
        url = gh("api", "graphql", "-f", f"query={query}", "-f", f"id={pr['id']}",
                 "-f", f"body={why}", "--jq", jq).strip()  # fmt: skip
        gh("pr", "merge", url, "--squash", "--auto")
        return url

    def close_issue(self, url: str, comment: str) -> None:
        """PT-231: an app's issue whose problem cleared. Closing a closed one is a no-op."""
        gh("issue", "close", url, "--comment", comment)


def paused() -> bool:
    return (STATE / "paused").exists()


def pause(why: str, at: datetime) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "paused").write_text(f"{local(at)} {why}\n")


def alone(problem: Problem) -> tuple[str | None, list[str]]:
    """PT-323: why the allowlist doesn't let a run for this problem fix alone (None: it does),
    and the actions it may take alone. Whatever it can't decide is ticket-only."""
    listed, why = load_allowlist()
    if listed is None:
        return why, []
    entry = listed["alerts"].get(problem.get("name")) if problem.get("kind") == "alert" else None
    if entry is None:
        return f"{problem.get('name')} isn't an alert in the allowlist: propose", []
    if entry.get("class") != "alone":
        return f"The allowlist says {problem['name']} is {entry.get('class')}", []
    rule = entry.get("alone_if")
    if rule:
        labels = problem.get("labels")
        if not isinstance(labels, dict):
            return f"{problem['name']} is alone only if its {rule['label']} label matches " \
                f"{rule['matches']}, and the problem carries no labels", []  # fmt: skip
        value = str(labels.get(rule["label"], ""))
        if not fnmatch(value, rule["matches"]):
            return f"{problem['name']} is alone only if its {rule['label']} label matches " \
                f"{rule['matches']}, not {value!r}", []  # fmt: skip
    return None, list(entry.get("actions", []))


def action_writes(actions: list[str]) -> list[str]:
    """The `writes` globs of these allowlist actions (PT-323)."""
    listed, _ = load_allowlist()  # unreadable: no writes, so a PR is held (PT-333)
    defined = listed["actions"] if listed else {}
    return [glob for name in actions for glob in defined.get(name, {}).get("writes", [])]


def only_ticket(
    state: dict[str, Any], prs: list[dict[str, Any]] | None, problem: Problem, at: datetime
) -> str | None:
    """Why this run may only ticket, or None: it may fix alone."""
    why, _ = alone(problem)
    if why:
        return why
    if prs is None:
        return "GitHub couldn't be read, so the PR limit can't be checked"
    if problem["id"] in state.get("reverted", []):
        return "A fix for this problem was reverted (it didn't clear it), so it isn't retried"
    open_prs = [f"#{pr['number']}" for pr in prs if pr["state"] == "OPEN"]
    if open_prs:
        return f"The agent's PR {', '.join(open_prs)} is still open (one at a time)"
    recent = [pr for pr in prs if at - parse_time(pr["created"]) < PR_WINDOW]
    if len(recent) >= PR_LIMIT:
        return f"The agent opened {len(recent)} PRs in 24 hours, its limit"
    return None


def never_alone() -> list[str]:
    """Every action's `never` globs in the allowlist (PT-285); without it, or unreadable
    (PT-333), everything."""
    listed, _ = load_allowlist()
    if listed is None:
        return ["*"]
    return [glob for action in listed["actions"].values() for glob in action.get("never", [])]


def brakes(
    state: dict[str, Any], prs: list[dict[str, Any]], current: list[Problem], at: datetime,
    hub: GitHub, dry_run: bool,
) -> list[str]:  # fmt: skip
    """Hold an open agent PR that is over the limit or changes a path the allowlist says is
    never alone (its auto-merge off, PT-324), auto-merge the rest, and revert a merged one
    whose problem is still listed FIX_CHECK after. Updates state; returns what it did."""
    did: list[str] = []
    held, verified = set(state.get("held_prs", [])), set(state.get("verified_prs", []))
    reverted = set(state.get("reverted", []))
    problem_of = state.get("pr_problems", {})  # PR number -> the problem whose run opened it
    listed = {p["id"] for p in current}
    monitor_read = not listed & {MONITOR_UNREACHABLE, MONITOR_DEGRADED}
    last_listed = state.setdefault("last_listed", {})  # a PR's problem -> when last listed
    for pid in set(problem_of.values()) & listed:
        last_listed[pid] = at.isoformat()
    to_close = state.setdefault("to_close", [])  # PT-252: tickets of fixes that cleared

    def stop(pr: dict[str, Any], why: str) -> None:
        text = (f"On-call agent paused: {why} ({pr['url']}, problem {pr['problem']}). "
                "Unpause: scripts/oncall-check.py unpause")  # fmt: skip
        if dry_run:
            did.append(f"would pause and post: {why} #{pr['number']}")
            return
        pause(f"{why}: {pr['url']}", at)
        did.append(f"paused, {why} #{pr['number']}; {post_to_slack(text)}")

    def turn_off(pr: dict[str, Any]) -> str:
        """PT-324: a held PR's auto-merge off, before the pause; "" if it is already off."""
        if not pr["auto_merge"]:
            return ""
        if dry_run:
            return f"would turn off auto-merge #{pr['number']}"
        try:
            hub.disable_auto_merge(pr)
            return f"turned off auto-merge #{pr['number']}"
        except subprocess.CalledProcessError as error:  # tried again next check
            return (f"turning off auto-merge #{pr['number']} FAILED "
                    f"({error.stderr.strip()[:100]}): turn it off by hand")  # fmt: skip

    writes = state.get("pr_writes", {})  # PR number -> its problem's actions' writes (PT-323)
    never = never_alone()
    by_age = sorted(prs, key=lambda pr: pr["created"])
    recent = [pr for pr in by_age if at - parse_time(pr["created"]) < PR_WINDOW]
    over = {pr["number"] for pr in recent[PR_LIMIT:]}
    for pr in by_age:
        n = pr["number"]
        pr = {**pr, "problem": problem_of.get(str(n), "unknown")}
        if pr["state"] == "OPEN" and n not in held:
            others_open = [
                p for p in by_age if p["state"] == "OPEN" and p["created"] < pr["created"]
            ]
            hit = [f for f in pr["files"] if any(fnmatch(f, g) for g in never)]
            allowed = writes.get(str(n), [])
            outside = [f for f in pr["files"] if not any(fnmatch(f, g) for g in allowed)]
            why = (
                f"its PR changes {', '.join(hit)}, {OWNER['name']}'s to merge" if hit
                else "a second agent PR open" if others_open
                else f"more than {PR_LIMIT} agent PRs in 24 hours" if n in over
                else f"its PR changes {', '.join(outside)}, outside what its problem's actions"
                " may write" if outside else None
            )  # fmt: skip
            if why:
                held.add(n)
                off = turn_off(pr)
                if off and "FAILED" not in off:
                    did.append(off)
                stop(pr, f"{why}; {off}" if "FAILED" in off else why)
            elif not pr["auto_merge"] and dry_run:
                did.append(f"would turn on auto-merge #{n}")
            elif not pr["auto_merge"]:
                try:
                    hub.auto_merge(pr)
                    did.append(f"turned on auto-merge #{n}")
                except subprocess.CalledProcessError as error:  # tried again next check
                    did.append(f"auto-merge #{n} failed: {error.stderr.strip()[:100]}")
        elif pr["state"] == "OPEN" and pr["auto_merge"]:  # held, its auto-merge still on
            did.append(turn_off(pr))
        since = at - parse_time(pr["merged"]) if pr["merged"] else None
        if (
            since and FIX_CHECK <= since < PR_WINDOW and str(n) in problem_of
            and n not in verified and monitor_read
        ):  # fmt: skip
            if pr["problem"] not in listed:
                verified.add(n)
                did.append(f"#{n} cleared {pr['problem']}")
                key = re.match(r"oncall: (PT-\d+):", pr.get("title", ""))
                if key:
                    last = last_listed.pop(pr["problem"], None)
                    to_close.append({"key": key[1], "url": pr["url"], "merged": pr["merged"],
                                     "problem": pr["problem"], "last_listed": last,
                                     "cleared": at.isoformat()})  # fmt: skip
                continue
            why = f"#{n} didn't clear {pr['problem']} 15 minutes after its merge"
            if dry_run:
                did.append(f"would revert #{n}: {why}")
                continue
            verified.add(n)
            reverted.add(pr["problem"])
            try:
                url = hub.revert(pr, f"The on-call check (PT-229): {why}. Reverted, and paused.")
                reverted_in = f"reverted in {url}"
            except subprocess.CalledProcessError as error:
                reverted_in = f"its revert FAILED ({error.stderr.strip()[:100]}): revert it by hand"
            stop({**pr, "url": f"{pr['url']}, {reverted_in}"}, why)
    state["held_prs"], state["verified_prs"] = sorted(held), sorted(verified)
    state["reverted"] = sorted(reverted)  # never forgotten: a reverted fix isn't retried
    return did


def close_cleared_issues(
    state: dict[str, Any], current: list[Problem], at: datetime, hub: GitHub, dry_run: bool
) -> list[str]:
    """PT-231: close each app issue the check keeps whose problem has left /api/problems."""
    issues: dict[str, str] = state.get("app_issues", {})  # issue URL -> its problem id
    listed = {p["id"] for p in current}
    if listed & {MONITOR_UNREACHABLE, MONITOR_DEGRADED}:
        return []  # the list couldn't be read: nothing has cleared that we know of
    did = []
    for url, pid in sorted(issues.items()):
        if pid in listed:
            continue
        if dry_run:
            did.append(f"would close {url}")
            continue
        comment = (
            f"The on-call check (PT-231): problem {pid} left servicemonitor's /api/problems"
            f" by {local(at)}. Closing; it reopens if the problem comes back."
        )
        try:
            hub.close_issue(url, comment)
        except subprocess.CalledProcessError as error:  # tried again next check
            did.append(f"closing {url} failed: {error.stderr.strip()[:100]}")
            continue
        del issues[url]
        did.append(f"closed {url}, {pid} cleared")
    state["app_issues"] = issues
    return did


def close_ticket(key: str, comment: str) -> None:
    """Comment the evidence on the ticket, then move it to Done, in a run that has only
    JIRA_TOOLS. Raises RuntimeError when the run doesn't say it did both."""
    text = (
        f"In Jira (cloudId {JIRA_CLOUD}), on {key}: add this comment with"
        " addOrEditJiraIssueComment, exactly as written between the lines, then move"
        " the ticket with transitionJiraIssue, targetStatus Done. Nothing else.\n"
        f"---\n{comment}\n---\n"
        f"End your answer with one line: `closed {key}` when both worked, else"
        " `failed: <what failed>`."
    )
    command = [
        "claude", "-p", text,
        "--tools", "",
        "--allowedTools", ",".join(JIRA_TOOLS),
        "--permission-mode", "dontAsk",
        "--permission-prompts", "none",
        "--setting-sources", "project",
        "--output-format", "json",
    ]  # fmt: skip
    try:
        done = subprocess.run(command, capture_output=True, text=True, cwd=ROOT,
                              timeout=TICKET_TIMEOUT.total_seconds())  # fmt: skip
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"run killed after {TICKET_TIMEOUT}") from error
    try:
        answer = str(json.loads(done.stdout).get("result", ""))
    except ValueError:
        answer = ""
    last = answer.strip().splitlines()[-1].strip("` ") if answer.strip() else ""
    if last != f"closed {key}":
        raise RuntimeError(last or f"exit {done.returncode}, no answer")


def close_fixed_tickets(
    state: dict[str, Any], close: Callable[[str, str], None], dry_run: bool
) -> list[str]:
    """PT-252: close the ticket of each agent fix the brakes confirmed, once. A failure leaves
    the ticket open for the owner and says so; it isn't tried again."""
    did = []
    for fix in state.get("to_close", []):
        key = fix["key"]
        if dry_run:
            did.append(f"would close {key}")
            continue
        last = local(parse_time(fix["last_listed"])) if fix["last_listed"] else "unknown"
        comment = (
            f"The on-call check (PT-252): the fix {fix['url']} merged at"
            f" {local(parse_time(fix['merged']))}. Its problem {fix['problem']} was last listed"
            f" in servicemonitor's /api/problems at {last}, and wasn't listed at"
            f" {local(parse_time(fix['cleared']))}, {int(FIX_CHECK.total_seconds() // 60)}"
            " minutes or more after the merge. The fix cleared it: closing."
        )
        try:
            close(key, comment)
            did.append(f"closed {key}")
        except (RuntimeError, OSError) as error:
            did.append(f"{key} left open, closing it failed ({str(error)[:100]})")
    if not dry_run:
        state["to_close"] = []
    return did


# --- one check -------------------------------------------------------------------------------


def check(
    at: datetime,
    *,
    dry_run: bool = False,
    wake: Callable[[], datetime | None] = mac_wake,
    node: Callable[[], datetime | None] = node_ready_since,
    problems: Callable[[], list[Problem]] = fetch_problems,
    start: Callable[[Problem, datetime, bool, str | None], tuple[str, str]] = run_claude,
    hub: GitHub | None = None,
    close: Callable[[str, str], None] = close_ticket,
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
    for key in ("held_prs", "verified_prs", "reverted"):
        new_state[key] = state.get(key, [])
    new_state["pr_problems"] = state.get("pr_problems", {})
    new_state["pr_writes"] = state.get("pr_writes", {})
    new_state["app_issues"] = state.get("app_issues", {})
    new_state["last_listed"] = state.get("last_listed", {})
    new_state["to_close"] = state.get("to_close", [])
    hub = hub or GitHub()
    try:
        prs: list[dict[str, Any]] | None = hub.agent_prs()
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        prs, notes = None, [*notes, f"agent PRs unread ({str(error)[:100]})"]
    did = brakes(new_state, prs, current, at, hub, dry_run) if prs is not None else []
    did += close_cleared_issues(new_state, current, at, hub, dry_run)
    did += close_fixed_tickets(new_state, close, dry_run)
    line = f"problems={len(current)} wake={local(last_wake) if last_wake else '-'}"
    if notes:
        line += " waiting: " + "; ".join(notes)
    if did:
        line += " | " + "; ".join(did)
    why = only_ticket(new_state, prs, chosen, at) if chosen else None
    if dry_run:  # writes nothing, and ignores the pause: it shows what would start
        started = start(chosen, at, True, why)[0] if chosen else "nothing to start"
        return f"{line} | dry run, {started}"
    if chosen is not None and paused():
        save(new_state)
        return f"{line} | paused: would start for {chosen['id']}"
    if chosen is not None:  # handled before the run: a crashed run isn't retried every 5 min
        new_state["handled"] = sorted({*new_state["handled"], chosen["id"]})
    save(new_state)
    if chosen is None:
        return line
    mode = f"ticket only: {why}" if why else "may fix alone"
    ran, answer = start(chosen, at, False, why)
    line += f" | started for {chosen['id']} ({mode}): {ran}"
    issue = app_issue(chosen, answer)
    if issue:  # kept until its problem clears, then the check closes it
        new_state["app_issues"][issue] = chosen["id"]
        line += f" | app issue {issue}"
        save(new_state)
    if prs is not None:  # what the run opened is its problem's: tie it, then brake it now
        line += tie_new_prs(new_state, {pr["number"] for pr in prs}, chosen, why, current, at, hub)
        save(new_state)
    return line


def tie_new_prs(
    state: dict[str, Any], before: set[int], problem: Problem, only: str | None,
    current: list[Problem],
    at: datetime, hub: GitHub,
) -> str:  # fmt: skip
    """The agent PRs that appeared during a run belong to its problem (one run at a time)."""
    try:
        prs = hub.agent_prs()
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as error:
        return f" | agent PRs unread after the run ({str(error)[:100]})"
    new = [str(pr["number"]) for pr in prs if pr["number"] not in before]
    state["pr_problems"] = state.get("pr_problems", {}) | dict.fromkeys(new, problem["id"])
    why, actions = alone(problem)
    writes = [] if only or why else action_writes(actions)  # a ticket-only run writes nothing
    state["pr_writes"] = state.get("pr_writes", {}) | dict.fromkeys(new, writes)
    did = brakes(state, prs, current, at, hub, dry_run=False)
    return f" | {'; '.join(did)}" if did else ""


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
    """Write the job and (re)load it. The first install leaves it paused."""
    target = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
    STATE.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        pause("paused at install; scripts/oncall-check.py unpause lets it start Claude", now())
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
    if args[:1] == ["pause"]:
        pause(" ".join(args[1:]) or "paused by hand", now())
        print(f"paused: {(STATE / 'paused').read_text().strip()}")
        return
    if args == ["unpause"]:
        (STATE / "paused").unlink(missing_ok=True)
        print("unpaused: the next check may start a run")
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
