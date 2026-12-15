#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Post staging's deploy result where CI can read it (PT-189).

    scripts/staging-status.py              # one pass: what launchd runs every 5 minutes
    scripts/staging-status.py --dry-run    # print what it would post; posts nothing
    scripts/staging-status.py install      # (re)install the launchd job; idempotent

CI can't reach the laptop cluster, so this job tells it how staging went. For each Argo CD
Application `<app>-staging` that is Synced and Healthy, it takes the service chart digest
Argo CD synced, finds the platform commit on main that pinned that digest in
apps/<app>/envs/staging.yaml, and posts the commit status `deploy/<app>-staging: success`
on it, as the `gh` login of whoever installed it. It reads the cluster only, and posts each
status once (STATE/posted.json). A pin that never got Synced and Healthy gets no status.
"""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
GITHUB = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]  # PT-279
PREFIX = yaml.safe_load((ROOT / "platform.yaml").read_text())["prefix"]  # PT-278
REPO = f"{GITHUB['org']}/{GITHUB['repo']}"
CHART_REPO = f"oci://ghcr.io/{GITHUB['org']}/charts/service"
STATE = Path(os.environ.get("STAGING_STATUS_STATE", Path.home() / f".local/state/{PREFIX}-staging"))
CONTEXT = "kind-shortly"
LABEL = f"com.{PREFIX}.staging-status"
INTERVAL_SECONDS = 300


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


def post(sha: str, app: str, digest: str) -> None:
    subprocess.run(
        ["gh", "api", f"repos/{REPO}/statuses/{sha}", "--silent",
         "-f", "state=success", "-f", f"context={status_context(app)}",
         "-f", f"description=Synced and Healthy on chart {digest[:19]}…"],
        check=True, capture_output=True, text=True,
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
    notes = []
    for app, digest in sorted(healthy_charts(json.loads(out.stdout)).items()):
        sha = pin_commit(ROOT, "origin/main", app, digest)
        if sha is None:
            notes.append(f"{app}: {digest[:19]}… has no pin commit on main")
            continue
        if [sha, app] in posted:
            continue
        if not dry_run:
            try:
                post(sha, app, digest)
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
