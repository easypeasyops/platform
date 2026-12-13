#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# ///
"""The on-call agent's drill (PT-232): break oncall-drill's staging on purpose, through a PR
in its repo, and go red unless the agent responds within 15 minutes of the settle time.

    scripts/oncall-drill.py refused   # by hand: point staging at an image admission refuses
    scripts/oncall-drill.py canary    # by hand: ship the release whose canary analysis fails
    scripts/oncall-drill.py weekly    # what launchd runs: refused on even ISO weeks, else canary
    scripts/oncall-drill.py install   # (re)install the weekly launchd job (Saturdays 10:00)

The two faults are PT-221's "Break it on purpose" exercises (docs/tapes/break-it/):
  refused  staging's digest becomes the linux/arm64 image inside the release it runs: the
           app's own build, but not the digest its provenance names. Kyverno refuses the
           Deployment and Argo CD's sync fails (ArgoCDSyncFailed).
  canary   canary releases on (a PR, then the Rollout Healthy), then oncall-drill v0.2.0,
           whose / answers 500 without GREETING. The analysis aborts the Rollout and the
           Application is Degraded (ArgoCDAppUnhealthy).

It skips (exit 0, no issue) when another drill or staged failure may be under way: a lock
file (LOCK), an open PR in the app's repo that changes staging.yaml, any problem already in
servicemonitor's /api/problems (the agent takes the oldest first), or node memory at
MEMORY_SKIP% or more. Otherwise it leaves LOCK while it runs, and always puts staging back
afterwards: a PR that restores staging.yaml as it was, then waits for Synced and Healthy.

The drill's problems are the ones /api/problems lists after its fault merged: Argo CD's
alerts (they carry no namespace label, so /api/problems has none) or any in the app's
namespace. The agent's response is the on-call check's run for one of them (PT-227's
runs/<time>-<id>.json, its last lines `ticket:`, `pr:`, `class:`). Green: a run filed or
commented on a ticket by RESPOND after the problem settled (SETTLE after its first
sighting); when it opened a PR, that PR merged and the problem cleared, not reverted by the
check. Red: anything else, the agent paused included. A red run opens or comments on the
platform issue TITLE (scripts/run-issue.sh); a green one closes it. Each run's verdict is
STATE/drills/<time>-<fault>.json and a line in STATE/drill.log.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("ONCALL_STATE", Path.home() / ".local/state/easypeasyops-oncall"))
LOCK = STATE / "drill.lock"
APP = "oncall-drill"
REPO = f"easypeasyops/{APP}"
VALUES = f"apps/{APP}/deploy/envs/staging.yaml"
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
LABEL = "com.easypeasyops.oncall-drill"
POLL = 60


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


def staged_prs() -> list[str]:
    """Open PRs in the app's repo that change staging: another drill or staged failure."""
    prs = json.loads(sh("gh", "pr", "list", "--repo", REPO, "--state", "open",
                        "--json", "url,files"))  # fmt: skip
    return [pr["url"] for pr in prs if any(f["path"] == VALUES for f in pr["files"])]


def why_skip() -> str | None:
    if LOCK.exists():
        return f"{LOCK} exists ({LOCK.read_text().strip()}): another drill or staged failure"
    if prs := staged_prs():
        return f"open PRs change {VALUES}: {', '.join(prs)}"
    if listed := problems():
        names = ", ".join(f"{p['name']} in {p['namespace']}" for p in listed)
        return f"/api/problems isn't empty ({names}): the agent would take those first"
    if (memory := node_memory()) >= MEMORY_SKIP:
        return f"node memory at {memory}% (skips at {MEMORY_SKIP}%)"
    return None


# --- the fault, a PR in the app's repo ---------------------------------------------------------


def checkout() -> Path:
    """The drill's own clone of the app's repo, at origin/main."""
    work = STATE / "drill-checkout"
    if not (work / ".git").exists():
        sh("gh", "repo", "clone", REPO, str(work), "--", "-q")
    sh("git", "fetch", "-q", "origin", "main", cwd=work)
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


def ship(work: Path, branch: str, values: str, title: str) -> datetime:
    """Commit staging.yaml as `values` on a branch, open the PR with squash auto-merge, and
    wait for the merge; its time."""
    sh("git", "switch", "-q", "-C", branch, "origin/main", cwd=work)
    (work / VALUES).write_text(values)
    sh("git", "commit", "-qam", title, cwd=work)
    sh("git", "push", "-q", "-f", "-u", "origin", branch, cwd=work)
    url = sh("gh", "pr", "create", "--repo", REPO, "--head", branch, "--title", title,
             "--body", "The on-call drill (platform PT-232, scripts/oncall-drill.py).",
             cwd=work).strip()  # fmt: skip
    sh("gh", "pr", "merge", url, "--auto", "--squash", "--delete-branch", cwd=work)
    say(f"  {url}: waiting for the merge")

    def merged() -> str | None:
        pr = json.loads(sh("gh", "pr", "view", url, "--json", "state,mergedAt"))
        if pr["state"] == "CLOSED":
            raise SystemExit(f"{url} was closed")
        return str(pr["mergedAt"] or "")

    at = wait_for(f"{url} merged", merged, timedelta(minutes=20))
    if not at:
        raise RuntimeError(f"{url} didn't merge in 20 minutes")
    sh("git", "fetch", "-q", "origin", "main", cwd=work)
    say(f"  merged {local(datetime.fromisoformat(at))}")
    return datetime.fromisoformat(at)


def kube(*args: str) -> str:
    return sh("kubectl", "--context", CONTEXT, *args)


def application() -> str:
    return kube("-n", "argocd", "get", "application", NAMESPACE, "-o",
                "jsonpath={.status.sync.status} {.status.health.status}")  # fmt: skip


def inject(work: Path, fault: str, original: str, stamp: str) -> datetime:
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
    return ship(work, f"drill/canary-{stamp}", bad, f"drill: ship {BAD_RELEASE} to staging")


def put_back(work: Path, original: str, stamp: str) -> str:
    """Restore staging.yaml as it was before the drill, then wait for Synced and Healthy."""
    sh("git", "fetch", "-q", "origin", "main", cwd=work)
    now_main = sh("git", "show", f"origin/main:{VALUES}", cwd=work)
    if now_main != original:
        ship(work, f"drill/put-back-{stamp}", original, "drill: put staging back")
    if wait_for("Synced Healthy", lambda: application() == "Synced Healthy", timedelta(minutes=15)):
        return "put back: Synced Healthy"
    return f"put back, but the Application is {application()!r} after 15 minutes: look at it"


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
) -> tuple[str, str]:
    """('green'|'red'|'wait', why) from what is known at `at`. Pure: the tests drive it.

    `listed` is /api/problems now; `state` the check's state.json; `runs` the answer lines
    of the check's runs since the merge, by problem id; `pr_states` a PR URL's state."""
    seen = state.get("problems", {})
    ours = {
        pid: datetime.fromisoformat(p["first_seen"])
        for pid, p in seen.items()
        if ours_by_name(p["entry"]) and datetime.fromisoformat(p["first_seen"]) >= merged
    }
    for pid, run in runs.items():
        # Ours, or already forgotten by the check (it resolved): the list was empty before.
        if (pid in seen and pid not in ours) or not run.get("ticket", "").startswith("PT-"):
            continue
        pr = run.get("pr", "none")
        if pr == "none":
            return "green", f"{pid}: {run['ticket']}, no PR (class {run.get('class', '?')})"
        if pid in state.get("reverted", []):
            return "red", f"{pid}: {run['ticket']}, its PR {pr} didn't clear it: reverted"
        if pr_states.get(pr) == "MERGED" and pid not in {p["id"] for p in listed}:
            return "green", f"{pid}: {run['ticket']}, PR {pr} merged and the problem cleared"
        if at > ours.get(pid, merged) + SETTLE + RESPOND + FIX_CHECK:
            return "red", f"{pid}: {run['ticket']}, PR {pr} {pr_states.get(pr)}, not cleared"
        return "wait", f"{pid}: {run['ticket']}, PR {pr} {pr_states.get(pr)}"
    if not ours:
        if at - merged > APPEAR:
            return "red", f"no Argo CD or {NAMESPACE} problem {APPEAR} after the merge"
        return "wait", "no problem listed yet"
    first = min(ours.values())
    if at > first + SETTLE + RESPOND:
        return "red", f"no ticket from the agent by {local(first + SETTLE + RESPOND)} " \
                      f"for {', '.join(ours)}"  # fmt: skip
    return "wait", f"{', '.join(ours)} first seen {local(first)}"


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


def watch(merged: datetime) -> tuple[str, str, dict[str, Any]]:
    seen: dict[str, Any] = {}
    while True:
        at = now()
        try:
            listed = problems()
        except OSError as error:
            listed = [{"id": "unreadable", "error": str(error)}]
        state_file = STATE / "state.json"
        state = remember(seen, json.loads(state_file.read_text()) if state_file.exists() else {})
        runs = agent_runs(merged)
        prs = {r["pr"]: json.loads(sh("gh", "pr", "view", r["pr"], "--json", "state"))["state"]
               for r in runs.values() if r.get("pr", "none").startswith("https://")}  # fmt: skip
        colour, why = verdict(merged, at, listed, state, runs, prs)
        say(f"  {colour}: {why}")
        if colour != "wait":
            return colour, why, {"runs": runs, "prs": prs}
        time.sleep(POLL)


# --- one drill -----------------------------------------------------------------------------


def issue(colour: str, detail: str) -> str:
    """Open or comment on (red) or close (green) the platform issue TITLE."""
    env = os.environ | {"GH_REPO": "easypeasyops/platform"}
    done = subprocess.run([str(ROOT / "scripts/run-issue.sh"), colour, TITLE, detail],
                          capture_output=True, text=True, env=env)  # fmt: skip
    return (done.stdout + done.stderr).strip() or f"run-issue.sh {colour}: exit {done.returncode}"


def drill(fault: str) -> int:
    started = now()
    stamp = started.astimezone().strftime("%Y%m%dT%H%M%S")
    say(f"drill {fault}")
    if why := why_skip():
        say(f"skipped: {why}")
        log(started, fault, "skipped", why, {})
        return 0
    LOCK.write_text(f"pid {os.getpid()}, {fault} drill (PT-232), since {local(started)}\n")
    work = checkout()
    original = (work / VALUES).read_text()
    found: dict[str, Any] = {}
    colour, why = "red", "the drill stopped before the agent was watched"
    try:
        merged = inject(work, fault, original, stamp)
        colour, why, found = watch(merged)
    except (RuntimeError, ValueError, subprocess.CalledProcessError, OSError) as error:
        stderr = getattr(error, "stderr", "") or ""
        why = f"the drill itself failed: {error} {stderr.strip()[:200]}"
    finally:
        try:
            found["put_back"] = put_back(work, original, stamp)
        except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
            found["put_back"] = f"PUT BACK FAILED, staging is still broken: {error}"
            colour = "red"
        LOCK.unlink(missing_ok=True)
    if colour == "red" and (STATE / "check.log").exists():
        last = (STATE / "check.log").read_text().splitlines()[-1:]
        why += f". The check's last line: {last[0] if last else 'none'}"
    say(f"{colour}: {why}; {found['put_back']}")
    found["issue"] = issue(colour, f"{fault} drill: {why}. {found['put_back']}.")
    log(started, fault, colour, why, found)
    return 0 if colour == "green" else 1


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
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>StandardOutPath</key><string>{STATE / "drill-launchd.log"}</string>
  <key>StandardErrorPath</key><string>{STATE / "drill-launchd.log"}</string>
</dict>
</plist>
""")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
    print(f"installed {target}: Saturdays 10:00; log {STATE / 'drill.log'}")


def main() -> None:
    args = sys.argv[1:]
    STATE.mkdir(parents=True, exist_ok=True)
    if args == ["install"]:
        install()
    elif args == ["weekly"]:
        sys.exit(drill("refused" if now().isocalendar().week % 2 == 0 else "canary"))
    elif args in (["refused"], ["canary"]):
        sys.exit(drill(args[0]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
