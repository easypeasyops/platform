#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# ///
"""The laptop's dead man's switch (PT-14): hear about it when alerting itself is down.

    uv run --script scripts/watchdog-receiver.py --repo <org>/<repo> [--port 9095] [--timeout 600]
        [--state FILE]

Run by launchd (scripts/watchdog-receiver.plist, installed by
scripts/install-watchdog-receiver.sh). Alertmanager sends the always-firing `Watchdog` alert
here about once a minute (the `watchdog` receiver, deploy/kind/monitoring-values.yaml), to
http://host.docker.internal:9095/. When no ping arrives for --timeout seconds of the laptop's
awake time while the cluster is up, it posts to #platform-alerts and shows a macOS
notification, once; the next ping posts a recovery.

- A laptop sleep adds nothing to the silence: it is counted on CLOCK_UPTIME_RAW, which
  stops while the Mac sleeps.
- A cluster that is down (`cluster.sh down` deletes the kind node; Docker stopped) raises
  nothing: the watch disarms, and the first ping after the cluster is back arms it again.
  The receiver starts disarmed too.
- The state file (default ~/.local/state/<prefix>/watchdog.json) says whether alerting
  is alive, for the on-call check (PT-227): `last_ping` on every ping, `checked` every 30 s.
- Slack's bot token comes from Keychain, as scripts/lib/slack.sh keeps it; never printed.

Listens on 127.0.0.1 only: Docker Desktop carries host.docker.internal to the laptop's
loopback.
"""

import argparse
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 9095
TIMEOUT = 600  # awake seconds with the cluster up and no ping
TICK = 30  # seconds between checks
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
STATE = Path.home() / f".local/state/{PREFIX}/watchdog.json"
NODE = "shortly-control-plane"  # kind's node container for kind-shortly
KEYCHAIN_SERVICE = f"{PREFIX}-slack-bot-token"  # SLACK_KEYCHAIN_SERVICE, scripts/lib/slack.sh
CHANNEL = "#platform-alerts"
# The platform's repo, <org>/<repo>, comes from --repo: the installer copies this script out
# of the checkout, and reads platform.yaml for it (PT-279).
RUNBOOK = "https://github.com/{repo}/blob/main/docs/RUNBOOK.md#when-alerting-itself-is-down"


def log(message: str) -> None:
    print(f"{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z} {message}", flush=True)


def awake_seconds() -> float:
    """Seconds the Mac has been awake since boot: CLOCK_UPTIME_RAW stops while it sleeps
    (macOS only; elsewhere, where the tests may run, the monotonic clock)."""
    return time.clock_gettime(getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))


def cluster_up() -> bool:
    """kind-shortly's node container runs. False when it doesn't, or Docker doesn't answer."""
    try:
        out = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", NODE],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        ).stdout
    except OSError, subprocess.TimeoutExpired:
        return False
    return out.strip() == "true"


def post_to_slack(text: str) -> None:
    token = subprocess.run(
        ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not token:
        log(f"no Slack token in Keychain ({KEYCHAIN_SERVICE}): not posted to {CHANNEL}")
        return
    request = urllib.request.Request(
        "https://slack.com/api/chat.postMessage",
        data=json.dumps({"channel": CHANNEL, "text": text}).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 (a fixed https URL)
            reply = json.load(response)
    except OSError as e:
        log(f"Slack post to {CHANNEL} failed: {e}")
        return
    # Slack answers 200 with ok: false for a refused post (invalid_auth, not_in_channel).
    log(
        f"posted to {CHANNEL}"
        if reply.get("ok")
        else f"Slack refused the post: {reply.get('error')}"
    )


def show_notification(title: str, text: str) -> None:
    script = [
        "on run argv",
        "display notification (item 2 of argv) with title (item 1 of argv)",
        "end run",
    ]
    args = [a for line in script for a in ("-e", line)]
    subprocess.run(["osascript", *args, title, text], capture_output=True, check=False)


def notify(title: str, text: str) -> None:
    log(f"{title}: {text}")
    post_to_slack(f"*{title}*\n{text}")
    show_notification(title, text)


class Watch:
    """The switch itself, on clocks and effects passed in, so tests run it on a fake clock."""

    def __init__(
        self,
        state: Path,
        repo: str,
        timeout: float = TIMEOUT,
        awake: Callable[[], float] = awake_seconds,
        wall: Callable[[], datetime] = lambda: datetime.now(UTC),
        cluster: Callable[[], bool] = cluster_up,
        alert: Callable[[str, str], None] = notify,
    ) -> None:
        self.state, self.timeout = state, timeout
        self.runbook = RUNBOOK.format(repo=repo)
        self.awake, self.wall, self.cluster, self.alert = awake, wall, cluster, alert
        self.lock = threading.Lock()
        self.armed = False
        self.alarm = False
        self.cluster_up: bool | None = None
        self.last_ping: datetime | None = None
        self.last_ping_awake = 0.0

    def ping(self) -> None:
        with self.lock:
            self.last_ping, self.last_ping_awake = self.wall(), self.awake()
            self.armed = True
            if self.alarm:
                self.alarm = False
                self.alert("Alerting is back", "Alertmanager's Watchdog pings arrive again.")
            self._save()

    def check(self) -> None:
        with self.lock:
            self.cluster_up = self.cluster()
            if not self.cluster_up:
                self.armed = False  # meant to be down: no alarm until it pings again
            elif (
                self.armed
                and not self.alarm
                and self.awake() - self.last_ping_awake >= self.timeout
            ):
                self.alarm = True
                last = (self.last_ping or self.wall()).astimezone()  # armed: set by a ping
                self.alert(
                    "Alerting is down",
                    f"No Watchdog ping from kind-shortly's Alertmanager for "
                    f"{self.timeout / 60:g} minutes (last {last:%H:%M %Z}): no alert can "
                    f"reach Slack. Runbook: {self.runbook}",
                )
            self._save()

    def _save(self) -> None:
        state = {
            "last_ping": self.last_ping.isoformat() if self.last_ping else None,
            "checked": self.wall().isoformat(),
            "cluster_up": self.cluster_up,
            "alarm": self.alarm,
            "timeout_seconds": self.timeout,
        }
        self.state.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n")
        os.replace(tmp, self.state)


def server(watch: Watch, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # Alertmanager's webhook: any POST is a ping
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            watch.ping()
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass  # a ping a minute: the state file has the last one

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="platform.yaml's <github.org>/<github.repo>")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--timeout", type=float, default=TIMEOUT, help="seconds")
    parser.add_argument("--state", type=Path, default=STATE)
    args = parser.parse_args()
    watch = Watch(args.state, args.repo, args.timeout)
    httpd = server(watch, args.port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log(
        f"listening on 127.0.0.1:{args.port}, alarm after {args.timeout:g}s awake without a "
        f"ping, state in {args.state}"
    )
    while True:
        watch.check()
        time.sleep(TICK)


if __name__ == "__main__":
    main()
