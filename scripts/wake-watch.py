#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# ///
"""Run `scripts/cluster.sh wake` by itself after the laptop wakes (PT-306).

    uv run --script scripts/wake-watch.py --cluster-sh <checkout>/scripts/cluster.sh
        [--state FILE] [--threshold SECONDS]

Run by launchd once a minute and at every wake (scripts/wake-watch.plist, installed by
scripts/install-wake-watch.sh). Each run compares the wall clock with the Mac's awake clock
(CLOCK_UPTIME_RAW, which stops while it sleeps): their gap grows by exactly the time slept.
When it grew by more than --threshold seconds (default 5 minutes) since the last run, a
wake is due, and it runs `cluster.sh wake` once:

- Docker not answering yet (it resumes after the Mac): it waits for the next run.
- The cluster down (no running kind node): nothing to wake, and nothing logged.
- Another `cluster.sh` step or a kind e2e running: it waits for the next run, so the wake
  doesn't overlap them (cluster.sh's lock, PT-308, would refuse it). A Docker-backed test in another
  session isn't seen; the wake is light (one container restarted).
- `cluster.sh wake` failing (the API server not back yet): it tries again on the next run,
  up to ATTEMPTS times.

`cluster.sh wake` switches the kube context to kind-shortly: it gets a copy of
~/.kube/config, so the context you work in stays as it was. The state file (default
~/.local/state/<prefix>/wake.json) keeps the clocks' last gap and a wake that is due.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

THRESHOLD = 300  # seconds of sleep that make a wake due
ATTEMPTS = 3  # runs of `cluster.sh wake` before a due wake is given up
NODE = "shortly-control-plane"  # kind's node container for kind-shortly
# Another cluster-loading step: `cluster.sh <step>` or a kind e2e (CLAUDE.md, one at a time).
BUSY = r"cluster\.sh (up|create|install|wake|down)|kind-e2e\.sh"
# platform.yaml's prefix (PT-278): the plist passes it, since launchd runs a copy away from the
# file; run from the checkout, the script reads the file.
PREFIX = (
    os.environ.get("PLATFORM_PREFIX")
    or re.findall(
        r"^prefix: *(\S+)",
        (Path(__file__).resolve().parents[1] / "platform.yaml").read_text(),
        re.M,
    )[0]
)
STATE = Path.home() / f".local/state/{PREFIX}/wake.json"


def log(message: str) -> None:
    print(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z} {message}", flush=True)


def awake_seconds() -> float:
    """Seconds the Mac has been awake since boot: CLOCK_UPTIME_RAW stops while it sleeps
    (macOS only; elsewhere, where the tests may run, the monotonic clock)."""
    return time.clock_gettime(getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))


def cluster() -> str:
    """kind-shortly's node: "up", "down" (no running node), or "unknown" (Docker not answering)."""
    try:
        done = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", NODE],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return "unknown"
    if done.returncode == 0:
        return "up" if done.stdout.strip() == "true" else "down"
    return "down" if "no such object" in done.stderr.lower() else "unknown"


def busy() -> bool:
    """Another cluster-loading step runs."""
    return subprocess.run(["pgrep", "-f", BUSY], capture_output=True, check=False).returncode == 0


def run_wake(cluster_sh: Path) -> bool:
    """`cluster.sh wake`, on a copy of the kubeconfig; its output goes to the log."""
    env = dict(os.environ)
    kubeconfig = Path(os.environ.get("KUBECONFIG", Path.home() / ".kube/config"))
    with tempfile.TemporaryDirectory() as tmp:
        if kubeconfig.is_file():
            env["KUBECONFIG"] = str(shutil.copy(kubeconfig, Path(tmp) / "config"))
        try:
            done = subprocess.run(
                ["bash", str(cluster_sh), "wake"],
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        except subprocess.TimeoutExpired:
            log("cluster.sh wake: no answer in 300s")
            return False
    for line in (done.stdout + done.stderr).splitlines():
        log(f"cluster.sh wake: {line}")
    return done.returncode == 0


def load(state_file: Path) -> dict[str, float]:
    """The last run's state, or none: a file that doesn't parse or lacks its keys (PT-331) is
    logged and dropped, so one bad write can't stop every later run."""
    if not state_file.exists():
        return {}
    try:
        state = json.loads(state_file.read_text())
        if not isinstance(state, dict) or not {"offset", "awake", "due"} <= state.keys():
            raise ValueError("not the run's three keys")
        return {"offset": float(state["offset"]), "awake": float(state["awake"]),
                "due": int(state["due"])}  # fmt: skip
    except (OSError, ValueError, TypeError) as error:
        log(f"{state_file} is damaged ({error}): starting fresh")
        return {}


def tick(
    state_file: Path,
    wall: float,
    awake: float,
    threshold: float,
    cluster: Callable[[], str],
    busy: Callable[[], bool],
    wake: Callable[[], bool],
) -> None:
    """One run: note a sleep longer than threshold, then run a due wake if it can. The wall
    clock minus the awake clock is constant while the Mac is awake and grows by the time
    slept; a restart (the awake clock going back) starts a fresh cluster, and is no sleep."""
    state = load(state_file)
    due = state.get("due", 0)
    offset = wall - awake
    if awake < state.get("awake", awake):
        due = 0
    elif "offset" in state and offset - state["offset"] > threshold:
        log(f"the laptop slept {(offset - state['offset']) / 60:.0f} minutes: a wake is due")
        due = ATTEMPTS
    if due:
        match cluster():
            case "down":
                due = 0
            case "up" if busy():
                log("another cluster.sh step runs: waiting for it")
            case "up" if wake():
                due = 0
                log("done")
            case "up":
                due -= 1
                if not due:
                    log(f"gave up after {ATTEMPTS} tries: run scripts/cluster.sh wake by hand")
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_name(state_file.name + ".tmp")
    tmp.write_text(json.dumps({"offset": offset, "awake": awake, "due": due}) + "\n")
    tmp.replace(state_file)  # a run cut off mid-write leaves the old state, never a partial one


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cluster-sh", type=Path, required=True, help="the checkout's cluster.sh")
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--threshold", type=float, default=THRESHOLD, help="seconds")
    args = parser.parse_args()
    tick(
        args.state,
        time.time(),
        awake_seconds(),
        args.threshold,
        cluster,
        busy,
        lambda: run_wake(args.cluster_sh),
    )


if __name__ == "__main__":
    main()
