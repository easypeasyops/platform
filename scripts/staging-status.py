#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3", "pyjwt[crypto]==2.10.1"]
# ///
"""Post staging's deploy result where CI can read it (PT-189).

    scripts/staging-status.py              # one pass: what launchd runs every 5 minutes
    scripts/staging-status.py --dry-run    # print what it would post; posts nothing
    scripts/staging-status.py install      # (re)install the launchd job; idempotent
    scripts/staging-status.py load-key <file.pem>   # the GitHub App's key into Keychain

CI can't reach the laptop cluster, so this job tells it how staging went. For each Argo CD
Application `<app>-staging` that is Synced and Healthy, it takes the service chart digest
Argo CD synced, finds the platform commit on main that pinned that digest in
apps/<app>/envs/staging.yaml, and posts the commit status `deploy/<app>-staging: success`
on it. It posts as the GitHub App platform.yaml's `stagingStatus` names, with the key
`load-key` put in Keychain (PT-290); without `stagingStatus`, as the `gh` login of whoever
installed it, which the prod-pin check doesn't count. It reads the cluster only, and posts each
status once (STATE/posted.json). A pin that never got Synced and Healthy gets no status.
"""

import base64
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
GITHUB = CONFIG["github"]  # PT-279
PREFIX = CONFIG["prefix"]  # PT-278
APP = CONFIG.get("stagingStatus")  # the GitHub App that posts (PT-290); None: the gh login
REPO = f"{GITHUB['org']}/{GITHUB['repo']}"
CHART_REPO = f"oci://ghcr.io/{GITHUB['org']}/charts/service"
STATE = Path(os.environ.get("STAGING_STATUS_STATE", Path.home() / f".local/state/{PREFIX}-staging"))
CONTEXT = "kind-shortly"
LABEL = f"com.{PREFIX}.staging-status"
INTERVAL_SECONDS = 300
# The App's private key, base64, in pieces <service>.0, .1, ...: security -i reads lines of
# under 4 KB, and the key is near that (scripts/lib/app-env.sh does the same).
KEY_SERVICE = f"{PREFIX}-staging-status-key"
KEY_PIECE = 3000


def status_context(app: str) -> str:
    """The commit status's name; the prod-pin check reads the same one."""
    return f"deploy/{app}-staging"


def healthy_charts(applications: dict[str, Any]) -> dict[str, str]:
    """{app: chart digest} for each <app>-staging Application Synced and Healthy on it."""
    found = {}
    for item in applications.get("items", []):
        name = item["metadata"]["name"]
        status = item.get("status", {})
        if not name.endswith("-staging"):
            continue
        if status.get("sync", {}).get("status") != "Synced":
            continue
        if status.get("health", {}).get("status") != "Healthy":
            continue
        sources = item["spec"].get("sources", [])
        revisions = status["sync"].get("revisions", [])
        for source, revision in zip(sources, revisions, strict=False):
            if source.get("repoURL") != CHART_REPO or not revision.startswith("sha256:"):
                continue
            # `enabled: false` in the env file: the chart runs nothing, so it proves nothing
            parameters = source.get("helm", {}).get("parameters", [])
            if {"name": "suspended", "value": "true"} in parameters:
                continue
            found[name.removesuffix("-staging")] = revision
    return found


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout


def pin_commit(root: Path, ref: str, app: str, digest: str) -> str | None:
    """The newest commit on ref that put `digest:` <digest> into staging's file."""
    path = f"apps/{app}/envs/staging.yaml"
    changed = git(root, "log", "--format=%H", "-S", f"digest: {digest}", ref, "--", path)
    for sha in changed.split():  # newest first; -S also lists the commits that removed it
        shown = subprocess.run(
            ["git", "-C", str(root), "show", f"{sha}:{path}"], capture_output=True, text=True
        )  # fails where that commit deleted the file
        if shown.returncode == 0 and f"digest: {digest}" in shown.stdout:
            return sha
    return None


def load_key(pem: Path) -> None:
    """Put the App's key into Keychain, through stdin only, replacing the pieces there."""
    b64 = base64.b64encode(pem.read_bytes()).decode()
    pieces = [b64[i : i + KEY_PIECE] for i in range(0, len(b64), KEY_PIECE)]
    lines = "".join(
        f"add-generic-password -U -a {os.environ['USER']} -s {KEY_SERVICE}.{i} -w {piece}\n"
        for i, piece in enumerate(pieces)
    )
    subprocess.run(["security", "-i"], input=lines, text=True, check=True, capture_output=True)
    n = len(pieces)
    while subprocess.run(["security", "delete-generic-password", "-s", f"{KEY_SERVICE}.{n}"],
                         capture_output=True).returncode == 0:  # fmt: skip
        n += 1
    print(f"loaded {len(pieces)} pieces into Keychain {KEY_SERVICE}.*; delete {pem} now")


def app_key() -> str:
    pieces: list[str] = []
    while True:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", f"{KEY_SERVICE}.{len(pieces)}", "-w"],
            capture_output=True, text=True,
        )  # fmt: skip
        if out.returncode:
            break
        pieces.append(out.stdout.strip())
    if not pieces:
        raise RuntimeError(f"no App key in Keychain {KEY_SERVICE}.0: run load-key")
    return base64.b64decode("".join(pieces)).decode()


def app_token(app: dict[str, Any]) -> str:
    """An hour's installation token for the App, limited to commit statuses on REPO."""
    import jwt  # type: ignore[import-not-found,unused-ignore] # only the App path needs it; the tests import this module without it

    now = int(datetime.now(UTC).timestamp())
    signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(app["appId"])},
                        app_key(), algorithm="RS256")  # fmt: skip

    def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        request = Request(
            f"https://api.github.com{path}", method=method,
            data=json.dumps(body).encode() if body else None,
            headers={"Authorization": f"Bearer {signed}",
                     "Accept": "application/vnd.github+json"},
        )  # fmt: skip
        with urlopen(request, timeout=20) as response:  # noqa: S310 (a fixed https URL)
            return json.load(response)

    installation = call("GET", f"/repos/{REPO}/installation")["id"]
    token: str = call("POST", f"/app/installations/{installation}/access_tokens",
                      {"repositories": [GITHUB["repo"]], "permissions": {"statuses": "write"}},
                      )["token"]  # fmt: skip
    return token


def post(sha: str, app: str, digest: str, token: str | None) -> None:
    subprocess.run(
        ["gh", "api", f"repos/{REPO}/statuses/{sha}", "--silent",
         "-f", "state=success", "-f", f"context={status_context(app)}",
         "-f", f"description=Synced and Healthy on chart {digest[:19]}…"],
        check=True, capture_output=True, text=True,
        env=os.environ | {"GH_TOKEN": token} if token else None,
    )  # fmt: skip


def run(dry_run: bool) -> str:
    """One pass; returns its log line."""
    out = subprocess.run(
        ["kubectl", "--context", CONTEXT, "-n", "argocd", "get", "applications",
         "--request-timeout=10s", "-o", "json"],
        capture_output=True, text=True,
    )  # fmt: skip
    if out.returncode:
        return f"no cluster: {out.stderr.strip()[:200]}"
    try:
        git(ROOT, "fetch", "--quiet", "origin", "main")
    except subprocess.CalledProcessError as error:
        return f"no fetch: {error.stderr.strip()[:200]}"
    posted_file = STATE / "posted.json"
    posted = json.loads(posted_file.read_text()) if posted_file.exists() else []
    notes: list[str] = []
    token: str | None = None
    for app, digest in sorted(healthy_charts(json.loads(out.stdout)).items()):
        sha = pin_commit(ROOT, "origin/main", app, digest)
        if sha is None:
            notes.append(f"{app}: {digest[:19]}… has no pin commit on main")
            continue
        if [sha, app] in posted:
            continue
        if not dry_run:
            try:
                if APP and token is None:
                    token = app_token(APP)
                post(sha, app, digest, token)
            except (RuntimeError, OSError) as error:  # no key, or GitHub refused the App
                notes.append(f"{app}: not posted on {sha[:7]}: App {APP and APP['app']}: {error}")
                continue
            except subprocess.CalledProcessError as error:
                notes.append(f"{app}: not posted on {sha[:7]}: {error.stderr.strip()[:200]}")
                continue
            posted.append([sha, app])
            tmp = STATE / "posted.json.tmp"
            tmp.write_text(json.dumps(posted, indent=1) + "\n")
            tmp.replace(posted_file)
        notes.append(f"{'would post' if dry_run else 'posted'} {status_context(app)} on {sha[:7]}")
    return "; ".join(notes) or "nothing new"


def plist() -> str:
    path = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:" + str(Path.home() / ".local/bin")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>{Path(__file__).resolve()}</string></array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>StartInterval</key><integer>{INTERVAL_SECONDS}</integer>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
  <key>StandardOutPath</key><string>{STATE / "launchd.log"}</string>
  <key>StandardErrorPath</key><string>{STATE / "launchd.log"}</string>
</dict>
</plist>
"""


def install() -> None:
    if "/.claude/worktrees/" in str(ROOT):
        sys.exit(f"install from the main checkout on main, not {ROOT}: launchd runs this file")
    target = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
    target.write_text(plist())
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
    print(f"installed {target}: every {INTERVAL_SECONDS}s; log {STATE / 'status.log'}")


def main() -> None:
    args = sys.argv[1:]
    STATE.mkdir(parents=True, exist_ok=True)
    if args == ["install"]:
        install()
        return
    if len(args) == 2 and args[0] == "load-key":
        load_key(Path(args[1]))
        return
    if args not in ([], ["--dry-run"]):
        sys.exit(__doc__)
    line = run(dry_run=args == ["--dry-run"])
    stamp = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    if args:
        print(line)
        return
    with (STATE / "status.log").open("a") as log:
        log.write(f"{stamp} {line}\n")


if __name__ == "__main__":
    main()
