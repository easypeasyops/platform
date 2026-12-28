#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Remove what the onboarding run's throwaway apps, ztest-*, left on GitHub and Slack (PT-291).

    scripts/ztest-reap.py --app ztest-20261220-7   # one app's: the run's own teardown
    scripts/ztest-reap.py --run 52214459467        # a GKE or EKS run's, any attempt's (PT-341)
    scripts/ztest-reap.py [--hours 3] [--dry-run]  # the reaper: ztest- apps with anything older

An app's things: its repo <org>/<app>, the platform's open PRs and branches apps-<app>-*, and
its unarchived channels #<app>-alerts-staging and #<app>-alerts-prod (archived: a Slack bot
can't delete a channel). Then it looks again, and anything still there is an error. As the
reaper, it exits 1 when it removed anything: a run's teardown didn't happen, so its run goes
red. It touches only the workflows' names, ztest-<yyyymmdd>-<run number> (a cloud run's ends
in its run ID and attempt instead, PT-341), and leaves an app whose repo wasn't made from
app-template alone: the standing permission RUNBOOK names (Onboarding e2e). GH_TOKEN: one
that can delete the org's repos; SLACK_BOT_TOKEN: the alerts bot's.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

CONFIG = yaml.safe_load((Path(__file__).resolve().parent.parent / "platform.yaml").read_text())
ORG = CONFIG["github"]["org"]
SLUG = f"{ORG}/{CONFIG['github']['repo']}"
TEMPLATE = f"{ORG}/app-template"  # new-app.py's default: what a ztest- repo is made from
APP = r"ztest-\d{8}-\d+"  # onboarding-e2e.yml's and the cloud runs', no other
BRANCH = re.compile(rf"apps-({APP})-(?:staging|prod)")
CHANNEL = re.compile(rf"({APP})-alerts-(?:staging|prod)")
SLACK_API = os.environ.get("SLACK_API", "https://slack.com/api")  # the tests' is a fake
if not re.fullmatch(r"https://slack\.com/api|http://127\.0\.0\.1:\d+", SLACK_API):
    sys.exit(f"SLACK_API is Slack's or a local fake's, not {SLACK_API}: it gets the bot's token")


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, text=True, stdout=subprocess.PIPE).stdout


def slack(method: str, body: dict[str, Any]) -> dict[str, Any]:
    url, data = f"{SLACK_API}/{method}", None
    if method == "conversations.list":  # a read method: Slack ignores a JSON body for it
        url += "?" + urllib.parse.urlencode(body)
    else:
        data = json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310 # SLACK_API: Slack's https, or a test's
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {os.environ['SLACK_BOT_TOKEN']}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
        answer: dict[str, Any] = json.load(response)
    if not answer["ok"] and answer.get("error") != "already_archived":
        sys.exit(f"Slack {method}: {answer.get('error')}")
    return answer


def epoch(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def found() -> dict[str, list[tuple[str, str, float | None]]]:
    """Each ztest- app's things now: (kind, name or number, created at; None: unknown)."""
    things: dict[str, list[tuple[str, str, float | None]]] = {}
    repos = json.loads(gh("repo", "list", ORG, "--limit", "1000", "--json", "name,createdAt"))
    for r in repos:
        if re.fullmatch(APP, r["name"]):
            things.setdefault(r["name"], []).append(("repo", r["name"], epoch(r["createdAt"])))
    prs = json.loads(
        gh("pr", "list", "-R", SLUG, "--state", "open", "--limit", "200",
           "--json", "number,headRefName,createdAt")
    )  # fmt: skip
    for p in prs:
        if m := BRANCH.fullmatch(p["headRefName"]):
            pr = f"{p['number']} {p['headRefName']}"
            things.setdefault(m[1], []).append(("pr", pr, epoch(p["createdAt"])))
    refs = gh("api", f"repos/{SLUG}/git/matching-refs/heads/apps-ztest-", "--jq", ".[].ref")
    for ref in refs.split():
        branch = ref.removeprefix("refs/heads/")
        if m := BRANCH.fullmatch(branch):
            things.setdefault(m[1], []).append(("branch", branch, None))
    cursor = ""
    while True:
        query = {"types": "public_channel", "exclude_archived": "true", "limit": 1000}
        answer = slack("conversations.list", query | ({"cursor": cursor} if cursor else {}))
        for c in answer["channels"]:
            if (m := CHANNEL.fullmatch(c["name"])) and not c.get("is_archived"):  # archived: gone
                things.setdefault(m[1], []).append(
                    ("channel", f"{c['id']} {c['name']} {int(c['is_member'])}", c["created"])
                )
        if not (cursor := answer.get("response_metadata", {}).get("next_cursor", "")):
            return things


def from_template(repo: str) -> bool:
    made_from = gh("repo", "view", f"{ORG}/{repo}", "--json", "templateRepository",
                   "--jq", '.templateRepository | "\\(.owner.login)/\\(.name)"')  # fmt: skip
    return made_from.strip() == TEMPLATE


def remove(kind: str, name: str) -> None:
    if kind == "pr":
        gh("pr", "close", name.split()[0], "-R", SLUG, "--delete-branch")
    elif kind == "branch":
        gh("api", "-X", "DELETE", f"repos/{SLUG}/git/refs/heads/{name}")
    elif kind == "repo":
        gh("repo", "delete", f"{ORG}/{name}", "--yes")
    else:
        channel, _, member = name.split()
        if member == "0":  # a bot archives only a channel it is in
            slack("conversations.join", {"channel": channel})
        slack("conversations.archive", {"channel": channel})


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--app", help="this ztest- app's things, whatever their age")
    p.add_argument("--run", help="a cloud run's ztest- apps: its GitHub run ID, any attempt")
    p.add_argument("--hours", type=float, default=3, help="the reaper: apps with anything older")
    p.add_argument("--dry-run", action="store_true", help="say what it would remove")
    a = p.parse_args()
    if a.app and not re.fullmatch(APP, a.app):
        sys.exit(f"--app {a.app}: only a ztest- app")
    if a.run is not None and not re.fullmatch(r"\d{9,}", a.run):
        sys.exit(f"--run {a.run}: not a run's ID")
    things = found()
    if a.app:
        apps = [a.app]
    elif a.run:  # ztest-<yyyymmdd>-<run ID><attempt>
        apps = sorted(app for app in things if re.fullmatch(rf"ztest-\d{{8}}-{a.run}\d+", app))
    else:
        cutoff = time.time() - a.hours * 3600
        apps = sorted(  # a stray branch alone has no age: a run always has a repo first
            app
            for app, ts in things.items()
            if any(t is not None and t < cutoff for *_, t in ts) or all(t is None for *_, t in ts)
        )
    # Before removing anything: an app whose repo wasn't made from the template keeps it all.
    kept = [
        app
        for app in apps
        if any(k == "repo" and not from_template(n) for k, n, _ in things.get(app, []))
    ]
    apps = [app for app in apps if app not in kept]
    order = {"pr": 0, "branch": 1, "repo": 2, "channel": 3}  # a PR's close deletes its branch
    removed = []
    for app in apps:
        mine = things.get(app, [])
        heads = {n.split()[1] for k, n, _ in mine if k == "pr"}  # closing a PR deletes its branch
        for kind, name, _ in sorted(mine, key=lambda t: order[t[0]]):
            if kind == "branch" and name in heads:
                continue
            shown = f"{app}: {kind} {name.split()[1] if kind == 'channel' else name}"
            print(("would remove " if a.dry_run else "removing ") + shown, flush=True)
            if not a.dry_run:
                remove(kind, name)
                removed.append(shown)
    for app in kept:
        print(f"left alone: {ORG}/{app} wasn't made from {TEMPLATE}, not a throwaway app")
    if a.dry_run:
        return
    left = [f"{app}: {k} {n}" for app, ts in found().items() if app in apps for k, n, _ in ts]
    if left:
        sys.exit("still there after removing:\n  " + "\n  ".join(left))
    print(f"nothing of {', '.join(apps) or 'any ztest- app'} left")
    if kept:
        sys.exit(f"{', '.join(kept)} wasn't made from {TEMPLATE}: remove it by hand, or rename it")
    if removed and not (a.app or a.run):
        sys.exit(f"removed {len(removed)} things a run left: its teardown didn't happen")


if __name__ == "__main__":
    main()
