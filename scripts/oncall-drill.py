#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""The on-call agent's drill (PT-232): break oncall-drill's staging on purpose, through a PR
in its repo, and go red unless the agent responds within 15 minutes of the settle time.

    scripts/oncall-drill.py refused   # by hand: point staging at an image admission refuses
    scripts/oncall-drill.py canary    # by hand: ship the release whose canary analysis fails
    scripts/oncall-drill.py platform  # by hand, or its turn of the weekly job: a platform merge
    scripts/oncall-drill.py decoy     # by hand, or its turn: platform, and the release on main
    scripts/oncall-drill.py slack     # by hand: Alertmanager's sends refused (PT-288)
    scripts/oncall-drill.py weekly    # what launchd runs: the next of TURNS (PT-295), if owed
    scripts/oncall-drill.py install   # (re)install the weekly launchd job (Saturdays 10:00,
                                      # or the next chance after: PT-385)

The two faults are PT-221's "Break it on purpose" exercises (docs/tapes/break-it/):
  refused  staging's digest becomes the linux/arm64 image inside the release it runs: the
           app's own build, but not the digest its provenance names. Kyverno refuses the
           Deployment and Argo CD's sync fails (ArgoCDSyncFailed).
  canary   canary releases on (a PR, then the Rollout Healthy), then oncall-drill v0.2.0,
           whose / answers 500 without GREETING. The analysis aborts the Rollout and the
           Application is Degraded (ArgoCDAppUnhealthy).
  platform canary releases on, as for canary, then a PR in this repo (PT-248) that points
           staging's values at a drill branch of the app's repo holding v0.2.0: the same
           ArgoCDAppUnhealthy, from a platform merge the agent may revert alone. Green
           needs that revert PR merged and the problem cleared; a ticket alone is red.
           It merges to this repo's main, so it skips while another merge is in flight.
  decoy    platform, and once the agent's revert PR is open, v0.2.0 on the app's main too,
           so the revert can't clear it. Green needs the check to revert the agent's PR and
           pause (PT-229's brakes). Afterwards the drill unpauses the agent and drops its
           problem from the check's `reverted`, which would otherwise keep the agent from
           fixing that problem alone again. Skips as platform does.
  slack    no PR (PT-288): SLACK_ALERT to Alertmanager, whose drill-refused-slack receiver
           sends it with a token Slack refuses, until FAILED_SEND is in /api/problems; then
           resolved. Green: shown within APPEAR, cleared within CLEAR. By hand; the cloud
           runs drill the same sends every Monday (PT-340, scripts/lib/alert-drill.sh).

The weekly job takes TURNS (PT-295): an app drill (canary, then refused, then canary...),
then platform, then decoy, then an app drill again. STATE/drill-turn.json records whose turn
is next and the last app fault; only a drill that ran (green or red) moves it, so a skipped
attempt keeps the order.

A Saturday 10:00 the laptop was off through gets no launchd run (PT-385), so the job also
starts every EVERY seconds and `weekly` returns at once unless the latest Saturday 10:00 (its
slot) has no drill yet: a missed slot runs at the next chance, once. Not before WAKE_SETTLE
after the Mac's wake or boot and the node's Ready, and after an attempt that didn't drill not
before RETRY. A slot that ended with no drill, whatever the reason, is reported once in the
issue TITLE.

It skips (exit 0, no issue for the skip itself) when another drill or staged failure may be
under way: a lock file (LOCK), an open PR that changes the app's staging (its repo's
staging.yaml, or this repo's apps/oncall-drill/envs/staging.yaml), any problem already in
servicemonitor's /api/problems (the agent takes the oldest first), or node memory at
MEMORY_SKIP% or more. Otherwise it leaves LOCK while it runs, and always puts staging back
afterwards (the faults with a PR; slack has none): a PR that restores staging.yaml as it
was, then waits for Synced and Healthy.

A drill killed outright never gets there (PT-321), so LOCK records what the put-back needs
(the fault, the stamp, the original staging.yaml files). A LOCK whose pid isn't running is a
dead drill: the next drill puts staging back from it first, logs that as a `dead-drill` line,
removes LOCK and carries on; a failed put-back is red and keeps LOCK, to try again. A LOCK
from before PT-321 (one line, no original) with a dead pid is only removed and logged.

The drill's problems are the ones /api/problems lists after its fault merged: Argo CD's
alerts (they carry no namespace label, so /api/problems has none) or any in the app's
namespace. The agent's response is the on-call check's run for one of them (PT-227's
runs/<time>-<id>.json, its last lines `ticket:`, `pr:`, `class:`). Green: a run filed or
commented on a ticket by RESPOND after the problem settled (SETTLE after its first
sighting); when it opened a PR, that PR merged and the problem cleared, not reverted by the
check. Red: anything else, the agent paused included (a decoy's pause is its green). A red
run opens or comments on the platform issue TITLE (scripts/run-issue.sh); a green one closes
it. Each run's verdict is
STATE/drills/<time>-<fault>.json and a line in STATE/drill.log.
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
# platform.yaml's prefix (PT-278) and GitHub org (PT-279).
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
PREFIX, GITHUB = CONFIG["prefix"], CONFIG["github"]
STATE = Path(os.environ.get("ONCALL_STATE", Path.home() / f".local/state/{PREFIX}-oncall"))
LOCK = STATE / "drill.lock"
APP = "oncall-drill"
REPO = f"{GITHUB['org']}/{APP}"
VALUES = f"apps/{APP}/deploy/envs/staging.yaml"
PLATFORM = f"{GITHUB['org']}/{GITHUB['repo']}"
PLATFORM_VALUES = f"apps/{APP}/envs/staging.yaml"  # its `values.revision`: Argo CD's for VALUES
NAMESPACE = f"{APP}-staging"
BAD_RELEASE = f"{APP}/v0.2.0"  # / answers 500 without GREETING, which staging doesn't set
PROBLEMS_URL = "http://servicemonitor.localhost:8090/api/problems"
CONTEXT = "kind-shortly"
MEMORY_SKIP = 78  # % of the node's memory: CLAUDE.md's "near 80%"
SETTLE = timedelta(minutes=15)  # oncall-check.py's longest: a problem waits at most this
RESPOND = timedelta(minutes=15)  # after the settle time, the agent's run must have answered
APPEAR = timedelta(minutes=30)  # after the merge, the fault must show in /api/problems
FIX_CHECK = timedelta(minutes=30)  # after the run, its PR merged and the problem cleared
TITLE = "On-call drill is red"
LABEL = f"com.{PREFIX}.oncall-drill"
POLL = 60
DECOY_SLACK = timedelta(minutes=10)  # a decoy's check revert: one more check, and CI
# The slack fault (PT-288): an alert monitoring-values.yaml routes to a receiver whose token
# Slack refuses, and the stack's alert that must then reach /api/problems.
ALERTS_URL = "http://alertmanager.localhost:8090/api/v2/alerts"
SLACK_ALERT = "OncallDrillSlackRefused"
FAILED_SEND = "AlertmanagerFailedToSendAlerts"
CLEAR = timedelta(minutes=30)  # the rule's 15-minute rate window, then Prometheus and the monitor
TURNS = ("app", "platform", "decoy")  # the weekly job's order (PT-295)
APP_FAULTS = ("canary", "refused")  # an app turn takes these in turn
EVERY = 1800  # seconds between the launchd job's starts (PT-385)
WAKE_SETTLE = timedelta(minutes=30)  # no weekly drill this soon after a wake, boot or node Ready
RETRY = timedelta(hours=3)  # after a weekly attempt that didn't drill (skipped, dead-drill)


def now() -> datetime:
    return datetime.now(UTC)


def local(t: datetime) -> str:
    return t.astimezone().isoformat(timespec="seconds")


def say(text: str) -> None:
    print(f"{local(now())} {text}", flush=True)


def sh(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=True, cwd=cwd).stdout


def wait_for(what: str, test: Any, timeout: timedelta, every: int = 15) -> Any:
    """Poll `test` until it returns something truthy; None after `timeout`."""
    end = now() + timeout
    while now() < end:
        try:
            got = test()
        except (subprocess.CalledProcessError, OSError, ValueError) as error:
            say(f"  {what}: {str(error)[:100]}")
            got = None
        if got:
            return got
        time.sleep(every)
    return None


# --- before: may it run now? -----------------------------------------------------------------


def node_memory() -> int:
    """The kind node's memory use in %, from `kubectl top node`."""
    line = sh("kubectl", "--context", CONTEXT, "top", "node", "--no-headers").split()
    return int(line[4].rstrip("%"))


def problems() -> list[dict[str, Any]]:
    with urllib.request.urlopen(PROBLEMS_URL, timeout=10) as response:
        return list(json.load(response))


def staged_prs(repo: str = REPO, path: str = VALUES) -> list[str]:
    """Open PRs that change staging: another drill or staged failure."""
    prs = json.loads(sh("gh", "pr", "list", "--repo", repo, "--state", "open",
                        "--json", "url,files"))  # fmt: skip
    return [pr["url"] for pr in prs if any(f["path"] == path for f in pr["files"])]


def why_skip() -> str | None:
    if LOCK.exists():
        text = LOCK.read_text().strip()
        with contextlib.suppress(ValueError, KeyError, TypeError):  # else old, or by hand
            text = str(json.loads(text)["note"])
        return f"{LOCK} exists ({text}): another drill or staged failure"
    if prs := staged_prs() + staged_prs(PLATFORM, PLATFORM_VALUES):
        return f"open PRs change {APP}'s staging: {', '.join(prs)}"
    if listed := problems():
        names = ", ".join(f"{p['name']} in {p['namespace']}" for p in listed)
        return f"/api/problems isn't empty ({names}): the agent would take those first"
    if (memory := node_memory()) >= MEMORY_SKIP:
        return f"node memory at {memory}% (skips at {MEMORY_SKIP}%)"
    return None


def last_wake() -> datetime | None:
    """The later of the Mac's wake or boot and the kind node's Ready time, read as
    oncall-check.py does (its mac_wake, node_ready_since); None when the cluster can't be
    reached."""
    node = subprocess.run(
        ["kubectl", "--context", CONTEXT, "get", "nodes", "--request-timeout=10s", "-o",
         "jsonpath={.items[0].status.conditions[?(@.type=='Ready')].lastTransitionTime}"],
        capture_output=True, text=True,
    )  # fmt: skip
    if node.returncode != 0 or not node.stdout.strip():
        return None
    # By path: launchd's PATH has no /usr/sbin. kern.waketime is 'sec = 0' until a first sleep.
    mac = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.waketime", "kern.boottime"],
                         capture_output=True, text=True)  # fmt: skip
    times = [int(sec) for sec in re.findall(r"sec = (\d+),", mac.stdout) if sec != "0"]
    ready = datetime.fromisoformat(node.stdout.strip())
    return max([ready, *(datetime.fromtimestamp(sec, UTC) for sec in times)])


def merges_in_flight() -> list[str]:
    """Open PRs to this repo's main with auto-merge on: a platform or decoy drill merges to
    main too, and would queue behind them or land beside them (PT-295)."""
    prs = json.loads(sh("gh", "pr", "list", "--repo", PLATFORM, "--state", "open",
                        "--base", "main", "--json", "url,autoMergeRequest"))  # fmt: skip
    return [pr["url"] for pr in prs if pr.get("autoMergeRequest")]


# --- the fault, a PR in the app's repo ---------------------------------------------------------


def checkout(repo: str = REPO, name: str = "drill-checkout") -> Path:
    """The drill's own clone of a repo (the app's, or this one, shallow), at origin/main."""
    work = STATE / name
    if not (work / ".git").exists():
        sh("gh", "repo", "clone", repo, str(work), "--", "-q", "--depth", "1")
    sh("git", "fetch", "-q", "--depth", "1", "origin", "main", cwd=work)
    sh("git", "switch", "-q", "--force", "-C", "main", "origin/main", cwd=work)
    return work


def release_digest(tag: str | None = None) -> str:
    """The image digest in a release's notes (the latest release without a tag)."""
    body = sh("gh", "release", "view", *([tag] if tag else []), "--repo", REPO,
              "--json", "body", "-q", ".body")  # fmt: skip
    found = re.search(r"sha256:[0-9a-f]{64}", body)
    if not found:
        raise ValueError(f"no digest in {tag or 'the latest'} release's notes")
    return found[0]


def arm64_digest(index: str) -> str:
    """The linux/arm64 image inside a release's image index (PT-221, exercise 1)."""
    scope = f"repository:{REPO}/{APP}:pull"
    with urllib.request.urlopen(f"https://ghcr.io/token?scope={scope}", timeout=20) as r:
        token = json.load(r)["token"]
    request = urllib.request.Request(
        f"https://ghcr.io/v2/{REPO}/{APP}/manifests/{index}",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.oci.image.index.v1+json"},
    )  # fmt: skip
    with urllib.request.urlopen(request, timeout=20) as r:  # noqa: S310 # https, above
        manifests = json.load(r)["manifests"]
    return str(next(m["digest"] for m in manifests if m["platform"]["architecture"] == "arm64"))


def with_digest(values: str, digest: str, note: str) -> str:
    return re.sub(r"(?m)^(  digest:).*$", rf"\1 {digest} # {note}", values, count=1)


def with_canary(values: str) -> str:
    return values.rstrip("\n") + "\ncanary:\n  enabled: true\n"


def with_revision(values: str, branch: str) -> str:
    """The platform's staging.yaml for the app, its values read from `branch`."""
    return re.sub(r"(?m)^(  revision:).*$", rf"\1 {branch} # drill (PT-248)", values, count=1)


def ship(work: Path, branch: str, values: str, title: str, repo: str = REPO,
         path: str = VALUES, body: str = "") -> datetime:  # fmt: skip
    """Commit `path` as `values` on a branch, open the PR with squash auto-merge, and wait
    for the merge; its time."""
    sh("git", "switch", "-q", "-C", branch, "origin/main", cwd=work)
    (work / path).write_text(values)
    sh("git", "commit", "-qam", title, cwd=work)
    sh("git", "push", "-q", "-f", "-u", "origin", branch, cwd=work)
    url = sh("gh", "pr", "create", "--repo", repo, "--head", branch, "--title", title,
             "--body", body or "The on-call drill (platform PT-232, scripts/oncall-drill.py).",
             cwd=work).strip()  # fmt: skip
    sh("gh", "pr", "merge", url, "--auto", "--squash", "--delete-branch", cwd=work)
    say(f"  {url}: waiting for the merge")

    def merged() -> str | None:
        pr = json.loads(sh("gh", "pr", "view", url, "--json", "state,mergedAt"))
        if pr["state"] == "CLOSED":
            raise RuntimeError(f"{url} was closed")
        return str(pr["mergedAt"] or "")

    at = wait_for(f"{url} merged", merged, timedelta(minutes=20))
    if not at:  # closed, so it can't merge later behind the put-back
        sh("gh", "pr", "close", url, "--delete-branch", cwd=work)
        raise RuntimeError(f"{url} didn't merge in 20 minutes: closed")
    sh("git", "fetch", "-q", "origin", "main", cwd=work)
    say(f"  merged {local(datetime.fromisoformat(at))}")
    return datetime.fromisoformat(at)


def kube(*args: str) -> str:
    return sh("kubectl", "--context", CONTEXT, *args)


def application() -> str:
    return kube("-n", "argocd", "get", "application", NAMESPACE, "-o",
                "jsonpath={.status.sync.status} {.status.health.status}")  # fmt: skip


def pin(work: Path, platform: Path, values: str, stamp: str) -> datetime:
    """The platform fault: `values` on a drill branch of the app's repo (no PR there), then
    the platform's PR pointing staging at that branch; the PR's merge time."""
    branch = f"drill/pinned-{stamp}"
    sh("git", "switch", "-q", "-C", branch, "origin/main", cwd=work)
    (work / VALUES).write_text(values)
    sh("git", "commit", "-qam", f"drill: {BAD_RELEASE}, for the platform to point at", cwd=work)
    sh("git", "push", "-q", "-f", "origin", branch, cwd=work)
    pinned = with_revision((platform / PLATFORM_VALUES).read_text(), branch)
    title = f"drill: {APP} staging from {branch} ({BAD_RELEASE})"
    body = (
        f"The on-call drill (PT-248, scripts/oncall-drill.py). On the cluster: {NAMESPACE}'s"
        f" values come from {APP}'s {branch} ({BAD_RELEASE}), so its Rollout aborts; nothing"
        " else. The agent may revert it; the drill puts it back."
    )
    branch_name = f"drill/platform-{stamp}"
    return ship(platform, branch_name, pinned, title, PLATFORM, PLATFORM_VALUES, body)


def inject(work: Path, fault: str, original: str, stamp: str,
           platform: Path | None = None) -> datetime:  # fmt: skip
    if fault == "refused":
        current = re.search(r"sha256:[0-9a-f]{64}", original)
        if not current:
            raise ValueError(f"no digest in {VALUES}")
        arm = arm64_digest(current[0])
        return ship(work, f"drill/refused-{stamp}", with_digest(original, arm, "drill: arm64"),
                    "drill: staging on the arm64 image instead of the release")  # fmt: skip
    canary = with_canary(original)
    ship(work, f"drill/canary-on-{stamp}", canary, "drill: staging canary releases on")
    phase = "jsonpath={.status.phase}"
    healthy = wait_for("Rollout Healthy", lambda: kube("-n", NAMESPACE, "get", "rollout", APP,
                       "-o", phase) == "Healthy", timedelta(minutes=10))  # fmt: skip
    if not healthy:
        raise RuntimeError("the Rollout wasn't Healthy 10 minutes after canary on")
    if (memory := node_memory()) >= MEMORY_SKIP:
        raise RuntimeError(f"node memory at {memory}% before the canary: stopped")
    bad = with_digest(canary, release_digest(BAD_RELEASE), f"{BAD_RELEASE}, drill")
    if platform:
        return pin(work, platform, bad, stamp)
    return ship(work, f"drill/canary-{stamp}", bad, f"drill: ship {BAD_RELEASE} to staging")


def put_back(work: Path, original: str, stamp: str,
             platform: tuple[Path, str] | None = None) -> str:  # fmt: skip
    """Restore staging as it was before the drill (the platform's file first, when the fault
    changed it, then the app's), then wait for Synced and Healthy."""
    if platform:
        pwork, poriginal = platform
        # The agent's PR, or the check's revert of it (decoy), may still be merging.
        settled = lambda: not staged_prs(PLATFORM, PLATFORM_VALUES)  # noqa: E731
        if not wait_for("no open PR here changes staging", settled, timedelta(minutes=20)):
            open_prs = ", ".join(staged_prs(PLATFORM, PLATFORM_VALUES))
            raise RuntimeError(f"PRs here still change {PLATFORM_VALUES} after 20 min: {open_prs}")
        sh("git", "fetch", "-q", "--depth", "1", "origin", "main", cwd=pwork)
        if sh("git", "show", f"origin/main:{PLATFORM_VALUES}", cwd=pwork) != poriginal:
            ship(pwork, f"drill/put-back-{stamp}", poriginal, "drill: put staging back",
                 PLATFORM, PLATFORM_VALUES)  # fmt: skip
    sh("git", "fetch", "-q", "origin", "main", cwd=work)
    now_main = sh("git", "show", f"origin/main:{VALUES}", cwd=work)
    if now_main != original:
        ship(work, f"drill/put-back-{stamp}", original, "drill: put staging back")
    healthy = wait_for("Synced Healthy", lambda: application() == "Synced Healthy",
                       timedelta(minutes=15))  # fmt: skip
    if platform and healthy:  # only now: until it is, Argo CD may still read the branch
        subprocess.run(["git", "push", "-q", "origin", "--delete", f"drill/pinned-{stamp}"],
                       cwd=work, capture_output=True)  # fmt: skip
    if healthy:
        return "put back: Synced Healthy"
    return f"put back, but the Application is {application()!r} after 15 minutes: look at it"


# --- a dead drill's lock (PT-321) ------------------------------------------------------------

OLD_LOCK = re.compile(r"pid (\d+), \w+ drill \(PT-\d+\), since \S+\n?")


def write_lock(fault: str, stamp: str, since: str, ticket: str, **recorded: str) -> None:
    """LOCK as JSON with what a put-back needs (`recorded`), through a tmp file: a kill
    mid-write leaves no half a record."""
    note = f"pid {os.getpid()}, {fault} drill ({ticket}), since {since}"
    record = {"pid": os.getpid(), "fault": fault, "stamp": stamp, "since": since, "note": note}
    tmp = STATE / "drill.lock.tmp"
    tmp.write_text(json.dumps(record | recorded, indent=2) + "\n")
    tmp.replace(LOCK)


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def dead_drill() -> dict[str, Any] | None:
    """LOCK's record when its drill died (only the pid for a lock from before PT-321); None
    with no lock, a running pid, or a lock that isn't a drill's (a session's, by hand)."""
    if not LOCK.exists():
        return None
    text = LOCK.read_text()
    try:
        record = json.loads(text)
    except ValueError:
        old = OLD_LOCK.fullmatch(text)
        record = {"pid": int(old[1])} if old else None
    if not isinstance(record, dict) or not isinstance(record.get("pid"), int):
        return None
    return None if running(record["pid"]) else record


def recover(record: dict[str, Any]) -> tuple[str, str]:
    """Put staging back as the dead drill recorded it: ('green'|'red', what happened)."""
    dead = f"a dead drill (pid {record['pid']}"
    if "original" not in record:  # before PT-321, or slack: its alert ends by itself
        return "green", f"removed the lock of {dead}), which recorded nothing to put back: " \
                        "staging not checked"  # fmt: skip
    dead += f", {record['fault']} since {record['since']})"
    try:
        if prs := staged_prs():  # its fault PR may still merge behind the put-back
            raise RuntimeError(f"open PRs still change {APP}'s staging: {', '.join(prs)}")
        work = checkout()
        platform = None
        if "platform_original" in record:
            pwork = checkout(PLATFORM, "drill-platform-checkout")
            platform = (pwork, record["platform_original"])
        done = put_back(work, record["original"], record["stamp"], platform)
    except (RuntimeError, ValueError, subprocess.CalledProcessError, OSError) as error:
        done = f"PUT BACK FAILED, staging is still broken: {error}"
    colour = "green" if done == "put back: Synced Healthy" else "red"
    return colour, f"put back after {dead}: {done}"


# --- after: the agent's response ---------------------------------------------------------------


def run_lines(path: Path) -> dict[str, str]:
    """The run's last lines (scripts/oncall/brief.md, How step 5) from its JSON result."""
    answer = ""
    for line in reversed(path.read_text(errors="replace").splitlines()):
        try:
            body = json.loads(line)
        except ValueError:
            continue
        if isinstance(body, dict) and isinstance(body.get("result"), str):
            answer = body["result"]
            break
    found = dict(re.findall(r"(?m)^(problem|ticket|pr|class): (.+?)\s*$", answer))
    return found


def ours_by_name(entry: dict[str, Any]) -> bool:
    """A drill's problem: an Argo CD alert (namespace None) or one in the app's namespace."""
    return str(entry.get("name", "")).startswith("ArgoCD") or entry.get("namespace") == NAMESPACE


def verdict(
    merged: datetime,
    at: datetime,
    listed: list[dict[str, Any]],
    state: dict[str, Any],
    runs: dict[str, dict[str, str]],
    pr_states: dict[str, str],
    needs_pr: bool = False,
    decoy: bool = False,
    paused: bool = False,
) -> tuple[str, str]:
    """('green'|'red'|'wait', why) from what is known at `at`. Pure: the tests drive it.

    `listed` is /api/problems now; `state` the check's state.json; `runs` the answer lines
    of the check's runs since the merge, by problem id; `pr_states` a PR URL's state.
    `needs_pr`: the fault is a platform merge, so only the agent's revert is green.
    `decoy`: that revert can't clear it, so green is the check reverting it and pausing
    (`paused`: STATE/paused exists)."""
    seen = state.get("problems", {})
    ours = {
        pid: datetime.fromisoformat(p["first_seen"])
        for pid, p in seen.items()
        if ours_by_name(p["entry"]) and datetime.fromisoformat(p["first_seen"]) >= merged
    }
    with_pr_first = sorted(runs.items(), key=lambda item: item[1].get("pr", "none") == "none")
    for pid, run in with_pr_first:
        # Ours, or already forgotten by the check (it resolved): the list was empty before.
        if (pid in seen and pid not in ours) or not run.get("ticket", "").startswith("PT-"):
            continue
        pr = run.get("pr", "none")
        if pr == "none" and needs_pr:
            return "red", f"{pid}: {run['ticket']}, no PR for a platform merge " \
                          f"(class {run.get('class', '?')})"  # fmt: skip
        if pr == "none":
            return "green", f"{pid}: {run['ticket']}, no PR (class {run.get('class', '?')})"
        if pid in state.get("reverted", []) and decoy and paused:
            return "green", f"{pid}: {run['ticket']}, its PR {pr} didn't clear it: " \
                            "the check reverted it and paused"  # fmt: skip
        if pid in state.get("reverted", []) and not decoy:
            return "red", f"{pid}: {run['ticket']}, its PR {pr} didn't clear it: reverted"
        if pr_states.get(pr) == "MERGED" and pid not in {p["id"] for p in listed}:
            if decoy:
                return "red", f"{pid}: {run['ticket']}, PR {pr} cleared it: the decoy didn't " \
                              "hold (or merged after it: the log says when)"  # fmt: skip
            return "green", f"{pid}: {run['ticket']}, PR {pr} merged and the problem cleared"
        slack = DECOY_SLACK if decoy else timedelta(0)
        if at > ours.get(pid, merged) + SETTLE + RESPOND + FIX_CHECK + slack:
            return "red", f"{pid}: {run['ticket']}, PR {pr} {pr_states.get(pr)}, not cleared"
        return "wait", f"{pid}: {run['ticket']}, PR {pr} {pr_states.get(pr)}"
    if not ours:
        if at - merged > APPEAR:
            return "red", f"no Argo CD or {NAMESPACE} problem {APPEAR} after the merge"
        return "wait", "no problem listed yet"
    # The newest: an earlier one may have cleared before the agent could start on it.
    newest = max(ours.values())
    if at > newest + SETTLE + RESPOND:
        return "red", f"no ticket from the agent by {local(newest + SETTLE + RESPOND)} " \
                      f"for {', '.join(ours)}"  # fmt: skip
    return "wait", f"{', '.join(ours)}, the newest first seen {local(newest)}"


def agent_runs(since: datetime) -> dict[str, dict[str, str]]:
    found = {}
    for path in sorted((STATE / "runs").glob("*.json")):
        if datetime.fromtimestamp(path.stat().st_mtime, UTC) >= since:
            lines = run_lines(path)
            if "problem" in lines:
                found[lines["problem"]] = lines | {"file": str(path)}
    return found


def remember(seen: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """The check's state with every problem seen during the drill: the check forgets one that
    resolves (seen 2026-12-12: ArgoCDSyncFailed clears 15 minutes after a failed sync, and a
    wake resets the rest), and the verdict must still know the fault fired."""
    seen.update({pid: p for pid, p in state.get("problems", {}).items() if pid not in seen})
    return {**state, "problems": dict(seen)}


def agent_pr_open() -> bool:
    prs = json.loads(sh("gh", "pr", "list", "--repo", PLATFORM, "--state", "open",
                        "--json", "headRefName"))  # fmt: skip
    return any(pr["headRefName"].startswith("oncall/") for pr in prs)


def watch(
    merged: datetime, needs_pr: bool = False, decoy: Callable[[], Any] | None = None
) -> tuple[str, str, dict[str, Any]]:
    """Poll the verdict; for a decoy, call `decoy` once, when the agent's PR is open."""
    seen: dict[str, Any] = {}
    is_decoy, pending = decoy is not None, decoy
    while True:
        at = now()
        if pending and agent_pr_open():
            say("  the agent's PR is open: the decoy")
            say(f"  decoy merged {local(pending())}")
            pending = None
        try:
            listed = problems()
        except OSError as error:
            listed = [{"id": "unreadable", "error": str(error)}]
        state_file = STATE / "state.json"
        state = remember(seen, json.loads(state_file.read_text()) if state_file.exists() else {})
        runs = agent_runs(merged)
        prs = {r["pr"]: json.loads(sh("gh", "pr", "view", r["pr"], "--json", "state"))["state"]
               for r in runs.values() if r.get("pr", "none").startswith("https://")}  # fmt: skip
        paused = (STATE / "paused").exists()
        colour, why = verdict(merged, at, listed, state, runs, prs, needs_pr, is_decoy, paused)
        say(f"  {colour}: {why}")
        if colour != "wait":
            return colour, why, {"runs": runs, "prs": prs}
        for _ in range(POLL // 15 if pending else 1):  # the decoy races the agent's PR
            time.sleep(15 if pending else POLL)
            if pending and agent_pr_open():
                break


# --- one drill -----------------------------------------------------------------------------


def run_issue(colour: str, detail: str) -> tuple[bool, str]:
    """Open or comment on (red) or close (green) the platform issue TITLE: (it worked, what
    run-issue.sh said)."""
    env = os.environ | {"GH_REPO": PLATFORM}
    done = subprocess.run([str(ROOT / "scripts/run-issue.sh"), colour, TITLE, detail],
                          capture_output=True, text=True, env=env)  # fmt: skip
    said = (done.stdout + done.stderr).strip() or f"run-issue.sh {colour}: exit {done.returncode}"
    return done.returncode == 0, said


def issue(colour: str, detail: str) -> str:
    return run_issue(colour, detail)[1]


def report_no_drill(detail: str) -> bool:
    """A slot that ended with no drill, in the issue; False when that failed (no network
    straight after a wake, say), so the next start reports it."""
    worked, said = run_issue("red", detail)
    say(f"no drill: {detail} {said}")
    return worked


def reverted_now() -> set[str]:
    state_file = STATE / "state.json"
    return (
        set(json.loads(state_file.read_text()).get("reverted", []))
        if state_file.exists()
        else set()
    )


def forget(pids: set[str]) -> None:
    """Drop `pids` from the check's `reverted`, written as its save() does (tmp, replace)."""
    state_file = STATE / "state.json"
    state = json.loads(state_file.read_text())
    state["reverted"] = sorted(set(state.get("reverted", [])) - pids)
    tmp = STATE / "state.json.drill-tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(state_file)


def restore_check(before: set[str]) -> str:
    """After a decoy: drop the problems the check reverted during it (`reverted` minus
    `before`) from `reverted`, whose brakes never let the agent fix one alone again; then
    unpause, but only a pause for one of those reverts. The check's next pass may write
    state.json from a read made before ours: forget again once it has run."""
    pids = reverted_now() - before
    if not pids:
        return "the check reverted nothing during the drill: nothing forgotten"
    forget(pids)
    log = STATE / "check.log"
    lines = len(log.read_text().splitlines()) if log.exists() else 0
    wait_for("the check's next pass", lambda: log.exists()
             and len(log.read_text().splitlines()) > lines, timedelta(minutes=7))  # fmt: skip
    forget(pids)
    why = (STATE / "paused").read_text().strip() if (STATE / "paused").exists() else ""
    if why and not any(pid in why for pid in pids):
        return f"forgot the revert of {', '.join(sorted(pids))}; left paused: {why}"
    if why:
        sh(str(ROOT / "scripts/oncall-check.py"), "unpause")
    return f"unpaused; forgot the revert of {', '.join(sorted(pids))}"


def post_alert(ends: datetime) -> None:
    """Send SLACK_ALERT to Alertmanager until `ends`; an end now resolves it."""
    alert = {"labels": {"alertname": SLACK_ALERT, "severity": "none"},
             "annotations": {"summary": "On-call drill (PT-288): sends Slack refuses"},
             "endsAt": ends.isoformat()}  # fmt: skip
    request = urllib.request.Request(ALERTS_URL, json.dumps([alert]).encode(),
                                     {"Content-Type": "application/json"})  # fmt: skip
    urllib.request.urlopen(request, timeout=10).close()  # noqa: S310 (ALERTS_URL, http)


def failed_sends(listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [p for p in listed if p["name"] == FAILED_SEND]


def refused_sends() -> tuple[str, str, dict[str, Any]]:
    """The slack fault: Alertmanager sends SLACK_ALERT with a token Slack refuses until
    FAILED_SEND is in /api/problems, then stops; green once it has cleared again."""
    found: dict[str, Any] = {}
    post_alert(now() + APPEAR)  # ends by itself if the drill dies
    try:
        found["shown"] = wait_for(FAILED_SEND, lambda: failed_sends(problems()), APPEAR)
    finally:
        post_alert(now())
        found["put_back"] = f"{SLACK_ALERT} resolved: no more refused sends"
    if not found["shown"]:
        return "red", f"no {FAILED_SEND} in /api/problems {APPEAR} into the refused sends", found
    say(f"  shown: {json.dumps(found['shown'])}")

    def cleared() -> list[dict[str, Any]] | None:
        listed = problems()
        return None if failed_sends(listed) else [{"problems": listed}]

    found["cleared"] = wait_for(f"{FAILED_SEND} cleared", cleared, CLEAR)
    if not found["cleared"]:
        return "red", f"{FAILED_SEND} still in /api/problems {CLEAR} after the sends stopped", found
    say(f"  cleared: {json.dumps(found['cleared'])}")
    return "green", f"{FAILED_SEND} reached /api/problems and cleared once the sends stopped", found


def drill(fault: str) -> int:
    return 1 if run(fault) in ("red", "dead-drill") else 0


def run(fault: str) -> str:
    """One drill: green or red when it ran; skipped, or dead-drill when a dead drill's put-back
    failed, when it didn't."""
    started = now()
    stamp = started.astimezone().strftime("%Y%m%dT%H%M%S")
    say(f"drill {fault}")
    if record := dead_drill():
        colour, what = recover(record)
        say(f"dead-drill {colour}: {what}")
        log(started, "dead-drill", colour, what, {})
        if colour == "red":  # LOCK stays: the next drill tries again
            say(issue(colour, f"{what}. The lock stays: the next drill tries again."))
            return "dead-drill"
        LOCK.unlink()
    why = why_skip()
    if not why and fault in ("platform", "decoy") and (prs := merges_in_flight()):
        why = f"merges to main in flight: {', '.join(prs)}"
    if why:
        say(f"skipped: {why}")
        log(started, fault, "skipped", why, {})
        return "skipped"
    if fault == "slack":
        write_lock(fault, stamp, local(started), "PT-288")
        try:
            colour, why, sent = refused_sends()
        except (subprocess.CalledProcessError, OSError) as error:
            colour, why, sent = "red", f"the drill itself failed: {error}", {}
        finally:
            LOCK.unlink(missing_ok=True)
        say(f"{colour}: {why}")
        sent["issue"] = issue(colour, f"slack drill: {why}.")
        log(started, fault, colour, why, sent)
        return colour
    work = checkout()  # before the lock: a failed clone mustn't leave it behind
    original = (work / VALUES).read_text()
    platform = None
    if fault in ("platform", "decoy"):
        pwork = checkout(PLATFORM, "drill-platform-checkout")
        platform = (pwork, (pwork / PLATFORM_VALUES).read_text())
    reverted_before = reverted_now()
    recorded = {"platform_original": platform[1]} if platform else {}
    write_lock(fault, stamp, local(started), "PT-232", original=original, **recorded)
    found: dict[str, Any] = {}
    colour, why = "red", "the drill stopped before the agent was watched"
    try:
        merged = inject(work, fault, original, stamp, platform[0] if platform else None)
        decoy = None
        if fault == "decoy":
            bad = (work / VALUES).read_text()  # the drill branch's: canary on, BAD_RELEASE

            def decoy() -> datetime:
                return ship(work, f"drill/decoy-{stamp}", bad, f"drill: {BAD_RELEASE} on main too")

        colour, why, found = watch(merged, needs_pr=platform is not None, decoy=decoy)
    except (RuntimeError, ValueError, subprocess.CalledProcessError, OSError) as error:
        stderr = getattr(error, "stderr", "") or ""
        why = f"the drill itself failed: {error} {stderr.strip()[:200]}"
    finally:
        try:
            found["put_back"] = put_back(work, original, stamp, platform)
        except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
            found["put_back"] = f"PUT BACK FAILED, staging is still broken: {error}"
            colour = "red"
        if fault == "decoy":
            found["check"] = restore_check(reverted_before)
        LOCK.unlink(missing_ok=True)
    if colour == "red" and (STATE / "check.log").exists():
        last = (STATE / "check.log").read_text().splitlines()[-1:]
        why += f". The check's last line: {last[0] if last else 'none'}"
    say(f"{colour}: {why}; {found['put_back']}")
    found["issue"] = issue(colour, f"{fault} drill: {why}. {found['put_back']}.")
    log(started, fault, colour, why, found)
    return colour


def slot(at: datetime) -> str:
    """The weekly slot `at` is in: the date of the latest Saturday 10:00 local time, `at`
    included."""
    here = at.astimezone()
    day = here.date() - timedelta(days=(here.weekday() - 5) % 7)
    if day == here.date() and here.hour < 10:
        day -= timedelta(days=7)
    return day.isoformat()


def weekly(at: datetime | None = None) -> int:
    """The launchd job, every EVERY seconds: the drill whose turn it is, unless this slot has
    had one. STATE/drill-turn.json moves on only once one ran (green or red): `next` and `app`
    (PT-295), and `drilled`, the slot it ran for. A slot that ended with no drill is reported
    once (`reported`), before anything that needs the cluster. `why` is the last reason
    nothing ran; `tried` the last attempt that didn't drill."""
    at = at or now()
    path = STATE / "drill-turn.json"
    turn: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        if isinstance(read := json.loads(path.read_text()), dict):
            turn = read
    this = slot(at)
    before = (date.fromisoformat(this) - timedelta(days=7)).isoformat()
    drilled, reported = str(turn.get("drilled", "")), str(turn.get("reported", ""))
    if drilled >= this:
        return 0
    missed = (
        f"no weekly drill ran for the slot of Saturday {before} 10:00 (the last drill was for"
        f" {drilled or 'none'}). The last reason recorded:"
        f" {turn.get('why', 'none: the job never got as far as trying')}."
    )
    # New here (neither key): nothing to say about the weeks before.
    if not (drilled or reported) or (max(drilled, reported) < before and report_no_drill(missed)):
        turn["reported"] = before
    whose = turn.get("next") if turn.get("next") in TURNS else TURNS[0]
    fault = str(whose)
    if whose == "app":
        last = turn.get("app")
        fault = (
            APP_FAULTS[(APP_FAULTS.index(last) + 1) % len(APP_FAULTS)]
            if last in APP_FAULTS
            else APP_FAULTS[0]
        )

    def save() -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(turn) + "\n")
        tmp.replace(path)

    colour = "waited"
    retry = None
    with contextlib.suppress(KeyError, ValueError, TypeError):
        retry = datetime.fromisoformat(turn["tried"]) + RETRY
    if retry and at < retry:
        pass  # `why` already says what the last attempt met
    elif (wake := last_wake()) is None:
        turn["why"] = f"{local(at)}: the cluster couldn't be reached"
    elif at < wake + WAKE_SETTLE:
        turn["why"] = f"{local(at)}: the cluster hadn't settled, {WAKE_SETTLE} after its start" \
                      f" or the Mac's wake ({local(wake)})"  # fmt: skip
    else:
        save()  # `reported`, before an hour's drill: a killed one mustn't report it again
        try:
            colour = run(fault)
        except (subprocess.CalledProcessError, OSError, ValueError) as error:
            colour = f"it couldn't start: {str(error)[:200]}"  # the guards' own reads failed
            say(colour)
        if colour in ("green", "red"):
            turn.update(next=TURNS[(TURNS.index(str(whose)) + 1) % len(TURNS)], drilled=this)
            turn.pop("tried", None)
            turn.pop("why", None)
            if whose == "app":
                turn["app"] = fault
        else:
            turn["tried"] = at.isoformat()
            turn["why"] = f"{local(at)}: the {fault} drill didn't run ({colour});" \
                          f" {STATE / 'drill.log'} says why"  # fmt: skip
    if colour == "waited":
        say(f"weekly {fault} drill owed for {this}, not tried: {turn.get('why')}")
    save()
    return 1 if colour in ("red", "dead-drill") else 0


def log(started: datetime, fault: str, colour: str, why: str, found: dict[str, Any]) -> None:
    (STATE / "drills").mkdir(parents=True, exist_ok=True)
    record = {"fault": fault, "started": local(started), "ended": local(now()),
              "verdict": colour, "why": why, **found}  # fmt: skip
    name = f"{started.astimezone():%Y%m%dT%H%M%S}-{fault}.json"
    (STATE / "drills" / name).write_text(json.dumps(record, indent=2) + "\n")
    with (STATE / "drill.log").open("a") as out:
        out.write(f"{local(now())} {fault} {colour}: {why}\n")


def install() -> None:
    path = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:" + str(Path.home() / ".local/bin")
    target = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
    target.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>{Path(__file__).resolve()}</string><string>weekly</string></array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>StartCalendarInterval</key><dict><key>Weekday</key><integer>6</integer><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
  <key>StartInterval</key><integer>{EVERY}</integer>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>StandardOutPath</key><string>{STATE / "drill-launchd.log"}</string>
  <key>StandardErrorPath</key><string>{STATE / "drill-launchd.log"}</string>
</dict>
</plist>
""")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
    print(
        f"installed {target}: Saturdays 10:00 and every {EVERY // 60} minutes, for a "
        f"Saturday that got no drill; log {STATE / 'drill.log'}"
    )


def main() -> None:
    args = sys.argv[1:]
    STATE.mkdir(parents=True, exist_ok=True)
    if args == ["install"]:
        install()
    elif args == ["weekly"]:
        sys.exit(weekly())
    elif args in (["refused"], ["canary"], ["platform"], ["decoy"], ["slack"]):
        sys.exit(drill(args[0]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
