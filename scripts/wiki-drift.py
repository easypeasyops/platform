#!/usr/bin/env python3
"""List the PLAT pages whose linked repo files changed after the page's last edit, and their
dead links (PT-222).

    scripts/wiki-drift.py [--space PLAT] [--out <file>]   # the Markdown report

Reads every current page of the Confluence space (API v2, a scoped token through
api.atlassian.com: CONFLUENCE_CLOUD_ID, CONFLUENCE_EMAIL, CONFLUENCE_API_TOKEN) and collects
its links to files and folders in easypeasyops repos (github.com/easypeasyops/<repo>/blob|tree
/<ref>/<path>). For each, from GitHub's API (GH_TOKEN): whether the path exists at <ref>
(one recursive tree per repo and ref), and the commits to it since the page's last edit.
A link to a commit SHA never changes; one to a branch follows it.

Prints the report, or writes it to --out, and in a workflow writes `stale=<n>` and `dead=<n>`
(pages) to GITHUB_OUTPUT. Exits 1 when a page is stale or has a dead link, as
terraform-drift.sh does on drift; exits 2 on an API error, with one line naming the status
and the endpoint, never a credential.
"""

import argparse
import base64
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

GITHUB = "https://api.github.com"
LINK = re.compile(
    r'href="https://github\.com/easypeasyops/([\w.-]+)/(?:blob|tree)/([^/"#?]+)/?([^"#?]*)'
)
COMMITS_SHOWN = 5

Fetch = Callable[[str, dict[str, str]], Any]


@dataclass(frozen=True)
class Link:
    repo: str
    ref: str
    path: str  # "" is the repo's root at ref

    @property
    def url(self) -> str:
        kind = "blob" if self.path else "tree"
        return f"https://github.com/easypeasyops/{self.repo}/{kind}/{self.ref}/{self.path}"


@dataclass
class Page:
    title: str
    url: str
    edited: str  # ISO 8601, the current version's
    links: list[Link] = field(default_factory=list)


def when(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp)


def subject(commit: dict[str, Any]) -> str:
    """A commit's first line in backticks: an @name or #n in it neither notifies nor links."""
    first = commit["commit"]["message"].splitlines()[0].replace("`", "'")
    return f"`{first}`"


def links(storage: str) -> list[Link]:
    """The page's links to easypeasyops files and folders, each once, in page order."""
    found: dict[Link, None] = {}
    for repo, ref, path in LINK.findall(storage):
        path = urllib.parse.unquote(html.unescape(path)).rstrip("/")
        found[Link(repo, urllib.parse.unquote(ref), path)] = None
    return list(found)


class ApiError(Exception):
    """An API refused a request: its status and endpoint, never the query or a credential."""

    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status} from GET {url.split('?')[0]}")
        self.status = status


def fetch_json(url: str, headers: dict[str, str]) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json", **headers})  # noqa: S310 (https only)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise ApiError(error.code, url) from None


def confluence_pages(fetch: Fetch, cloud_id: str, auth: str, space: str) -> list[Page]:
    base = f"https://api.atlassian.com/ex/confluence/{cloud_id}"
    headers = {"Authorization": f"Basic {auth}"}
    spaces = fetch(f"{base}/wiki/api/v2/spaces?keys={space}", headers)["results"]
    if not spaces:
        raise SystemExit(f"no space {space} (or the token can't read it)")
    url: str | None = (
        f"{base}/wiki/api/v2/spaces/{spaces[0]['id']}/pages?body-format=storage&limit=100"
    )
    pages: list[Page] = []
    while url:
        body = fetch(url, headers)
        site = body.get("_links", {}).get("base", "")
        for page in body["results"]:
            pages.append(
                Page(
                    title=page["title"],
                    url=site + page["_links"]["webui"],
                    edited=page["version"]["createdAt"],
                    links=links(page["body"]["storage"]["value"]),
                )
            )
        following = body.get("_links", {}).get("next")
        url = base + following if following else None
    return pages


def report(pages: list[Page], fetch: Fetch, token: str) -> tuple[str, int, int]:
    """The Markdown report and how many pages are stale and have dead links."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    trees: dict[tuple[str, str], set[str] | None] = {}
    commits: dict[Link, list[dict[str, Any]]] = {}

    def exists(link: Link) -> bool:
        key = (link.repo, link.ref)
        if key not in trees:
            try:
                tree = fetch(
                    f"{GITHUB}/repos/easypeasyops/{key[0]}/git/trees/{key[1]}?recursive=1", headers
                )
                trees[key] = {""} | {entry["path"] for entry in tree["tree"]}
            except ApiError as error:
                if error.status not in (404, 409, 422):
                    raise
                trees[key] = None  # the repo or the ref is gone
        paths = trees[key]
        return paths is not None and link.path in paths

    def changed(link: Link, since: str) -> list[dict[str, Any]]:
        if link not in commits:
            earliest = min((p.edited for p in pages if link in p.links), key=when)
            query = urllib.parse.urlencode(
                {"sha": link.ref, "path": link.path, "since": earliest, "per_page": 100}
            )
            commits[link] = fetch(
                f"{GITHUB}/repos/easypeasyops/{link.repo}/commits?{query}", headers
            )
        return [c for c in commits[link] if when(c["commit"]["committer"]["date"]) > when(since)]

    sections: list[str] = []
    stale = dead = 0
    for page in sorted(pages, key=lambda p: p.title):
        gone = [link for link in page.links if not exists(link)]
        moved = {
            link: found
            for link in page.links
            if link not in gone and (found := changed(link, page.edited))
        }
        if not gone and not moved:
            continue
        stale += bool(moved)
        dead += bool(gone)
        lines = [f"### [{page.title}]({page.url})", "", f"Last edited {page.edited[:10]}.", ""]
        for link, found in moved.items():
            shown = ", ".join(
                f"[{c['sha'][:7]}]({c['html_url']}) {subject(c)}" for c in found[:COMMITS_SHOWN]
            )
            more = f" and {len(found) - COMMITS_SHOWN} more" if len(found) > COMMITS_SHOWN else ""
            lines.append(f"- changed: [{link.repo}/{link.path or '.'}]({link.url}): {shown}{more}")
        lines += [f"- dead: [{link.repo}/{link.path or '.'}]({link.url})" for link in gone]
        sections.append("\n".join(lines))

    head = (
        f"{len(pages)} pages read: {stale} with linked files changed since their last edit, "
        f"{dead} with dead links. Fix a page with `/platform-wiki` (RUNBOOK, The weekly wiki "
        "drift check)."
    )
    return "\n\n".join([head, *sections]) + "\n", stale, dead


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--space", default="PLAT")
    parser.add_argument("--out", help="write the report here instead of printing it")
    args = parser.parse_args()

    try:
        return run(args.space, args.out)
    except ApiError as error:
        print(error, file=sys.stderr)
        return 2


def run(space: str, out_path: str | None) -> int:
    auth = base64.b64encode(
        f"{os.environ['CONFLUENCE_EMAIL']}:{os.environ['CONFLUENCE_API_TOKEN']}".encode()
    ).decode()
    pages = confluence_pages(fetch_json, os.environ["CONFLUENCE_CLOUD_ID"], auth, space)
    text, stale, dead = report(pages, fetch_json, os.environ.get("GH_TOKEN", ""))

    if out_path:
        with open(out_path, "w") as out:
            out.write(text)
    else:
        print(text, end="")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a") as out:
            out.write(f"stale={stale}\ndead={dead}\n")
    return 1 if stale or dead else 0


if __name__ == "__main__":
    sys.exit(main())
