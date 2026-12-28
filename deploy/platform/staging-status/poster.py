"""Post staging's deploy result where CI can read it, from inside the cluster (PT-353).

For each Argo CD Application <app>-staging that is Synced and Healthy, find the commit on
main that put the service chart digest it runs into apps/<app>/envs/staging.yaml, and post
the commit status deploy/<app>-staging: success on it, unless it is there already. A prod
chart pin needs that status (scripts/check-prod-follows-staging.py). An Application that
isn't Synced and Healthy gets none.

Runs as the CronJob beside this file (docs/RUNBOOK.md, Staging's deploy status), with the
standard library only. It keeps no state: GitHub's statuses say what was posted. The token is
an hour's, for commit statuses on this repo only; External Secrets makes it with the GitHub
App's key, which this pod never sees.
"""

import json
import os
import ssl
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APPLICATIONS = (
    "https://kubernetes.default.svc/apis/argoproj.io/v1alpha1/namespaces/argocd/applications"
)
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
TOKEN = Path("/token/token")
REACH_WITHIN = 60  # seconds: a run on wake may start before the cluster's DNS is back
COMMITS = 30  # how far back a pin is looked for, in commits that changed the env file


def fetch(request: Request, context: ssl.SSLContext | None = None) -> bytes:
    """The answer's body, waiting up to REACH_WITHIN for one; an HTTP error is an answer."""
    deadline = time.monotonic() + REACH_WITHIN
    while True:
        try:
            with urlopen(request, timeout=20, context=context) as response:  # noqa: S310 (fixed https URLs)
                body: bytes = response.read()
                return body
        except HTTPError:
            raise
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(5)


class GitHub:
    """The calls the poster makes to GitHub, as the App `app`, on `repo`."""

    def __init__(self, repo: str, token: str, app: str) -> None:
        self.repo, self.token, self.app = repo, token, app

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        accept: str = "application/vnd.github+json",
    ) -> bytes:
        return fetch(
            Request(
                f"https://api.github.com{path}",
                method=method,
                data=json.dumps(body).encode() if body else None,
                headers={"Authorization": f"Bearer {self.token}", "Accept": accept},
            )
        )

    def commits(self, path: str) -> list[str]:
        """The newest COMMITS commits on main that changed path, newest first."""
        query = f"sha=main&path={path}&per_page={COMMITS}"
        listed = json.loads(self.request("GET", f"/repos/{self.repo}/commits?{query}"))
        return [commit["sha"] for commit in listed]

    def file(self, path: str, sha: str) -> str:
        """path as of sha; empty where that commit deleted it."""
        url = f"/repos/{self.repo}/contents/{path}?ref={sha}"
        try:
            return self.request("GET", url, accept="application/vnd.github.raw+json").decode()
        except HTTPError as error:
            error.close()
            if error.code == 404:
                return ""
            raise

    def posted(self, sha: str, context: str) -> bool:
        """Whether the App's newest `context` status on sha is success."""
        path = f"/repos/{self.repo}/commits/{sha}/statuses?per_page=100"
        for status in json.loads(self.request("GET", path)):  # newest first
            creator = (status["creator"] or {}).get("login")
            if status["context"] == context and creator == f"{self.app}[bot]":
                return bool(status["state"] == "success")
        return False

    def post(self, sha: str, context: str, description: str) -> None:
        body = {"state": "success", "context": context, "description": description}
        self.request("POST", f"/repos/{self.repo}/statuses/{sha}", body)


def healthy_charts(applications: dict[str, Any], chart_repo: str) -> dict[str, str]:
    """{app: chart digest} for each <app>-staging Application Synced and Healthy on it."""
    found = {}
    for item in applications["items"]:
        name, status = item["metadata"]["name"], item.get("status", {})
        if not name.endswith("-staging"):
            continue
        if status.get("sync", {}).get("status") != "Synced":
            continue
        if status.get("health", {}).get("status") != "Healthy":
            continue
        sources = item["spec"].get("sources", [])
        for source, revision in zip(sources, status["sync"].get("revisions", []), strict=False):
            if source.get("repoURL") != chart_repo or not revision.startswith("sha256:"):
                continue
            # `enabled: false` in the env file: the chart runs nothing, so it proves nothing
            parameters = source.get("helm", {}).get("parameters", [])
            if {"name": "suspended", "value": "true"} in parameters:
                continue
            found[name.removesuffix("-staging")] = revision
    return found


def pin_commit(github: GitHub, app: str, digest: str) -> str | None:
    """The newest commit that put `digest:` <digest> into staging's file: it has it and the
    commit before it doesn't. A later edit that keeps the digest isn't the pin: the prod
    check (`git log -S`) doesn't look there."""
    path = f"apps/{app}/envs/staging.yaml"
    commits = github.commits(path)
    pinned = None  # the oldest commit so far of the newest run of commits with the digest
    for sha in commits:
        if f"digest: {digest}" in github.file(path, sha):
            pinned = sha
        elif pinned:
            return pinned
    # Down to the file's first commit, unless the list was cut short.
    return pinned if len(commits) < COMMITS else None


def run(applications: dict[str, Any], chart_repo: str, github: GitHub) -> tuple[list[str], bool]:
    """One pass: its log lines, and whether it could do all it had to."""
    lines, ok = [], True
    for app, digest in sorted(healthy_charts(applications, chart_repo).items()):
        context, short = f"deploy/{app}-staging", f"{digest[:19]}…"
        try:
            sha = pin_commit(github, app, digest)
            if sha is None:
                lines.append(f"{app}: {short} has no pin commit in main's last {COMMITS}")
            elif github.posted(sha, context):
                lines.append(f"{context} is on {sha[:7]}")
            else:
                github.post(sha, context, f"Synced and Healthy on chart {short}, from the cluster")
                lines.append(f"posted {context} on {sha[:7]}")
        except HTTPError as error:
            error.close()
            if error.code == 401:
                # After a sleep the token has expired until External Secrets renews it (within
                # 10 minutes); one it can't renew is ExternalSecretNotSyncing's to report.
                lines.append("GitHub refused the token (401): expired, until its next refresh")
                return lines, ok
            lines.append(f"{app}: not posted: {error} from {error.url}")
            ok = False
        except OSError as error:
            # It waited REACH_WITHIN already: every app's turn would outlast the Job's deadline.
            lines.append(f"{app}: not posted: no answer from GitHub: {error}")
            return lines, False
    return lines or ["no staging Application is Synced and Healthy"], ok


def main() -> int:
    request = Request(
        APPLICATIONS, headers={"Authorization": f"Bearer {(SA / 'token').read_text()}"}
    )
    applications = json.loads(fetch(request, ssl.create_default_context(cafile=SA / "ca.crt")))
    github = GitHub(os.environ["REPO"], TOKEN.read_text().strip(), os.environ["APP"])
    lines, ok = run(applications, os.environ["CHART_REPO"], github)
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
