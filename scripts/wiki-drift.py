#!/usr/bin/env python3
"""List the PLAT pages whose linked repo files changed after the page's last edit, and their
dead links (PT-222).

    scripts/wiki-drift.py --org <org> [--space PLAT] [--out <file>]   # the Markdown report

Reads every current page of the Confluence space (API v2, a scoped token through
api.atlassian.com: CONFLUENCE_CLOUD_ID, CONFLUENCE_EMAIL, CONFLUENCE_API_TOKEN) and collects
its links to files and folders in --org's repos (github.com/<org>/<repo>/blob|tree
/<ref>/<path>). For each, from GitHub's API (GH_TOKEN): whether the path exists at <ref>
(one recursive tree per repo and ref), and the commits to it since the page's last edit.
A link to a commit SHA never changes; one to a branch follows it. docs/RUNBOOK.md and
docs/DESIGN.md change daily (PT-246): a link to one of them counts as changed only when the
section its #anchor names (GitHub's heading slug) differs from the file as of the page's last
edit, and then only the commits after which that section reads differently are listed
(PT-249); a missing heading is a dead link, and a link to them without an anchor never changes.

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
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Self

GITHUB = "https://api.github.com"
LINK = (
    r'href="https://github\.com/{org}/([\w.-]+)/(?:blob|tree)/([^/"#?]+)/?([^"#?]*)'
    r'(?:\?[^"#]*)?(?:#([^"]*))?'
)
SECTIONED = {"docs/RUNBOOK.md", "docs/DESIGN.md"}
LINE_ANCHOR = re.compile(r"L\d+(?:-L\d+)?")
HEADING = re.compile(r"(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
COMMITS_SHOWN = 5
PER_PAGE = 100  # one page of a path's commits; older ones aren't fetched

Fetch = Callable[[str, dict[str, str]], Any]


@dataclass(frozen=True)
class Link:
    org: str
    repo: str
    ref: str
    path: str  # "" is the repo's root at ref
    anchor: str = ""  # a heading's slug, only in a SECTIONED file

    @property
    def file(self) -> Self:
        return replace(self, anchor="")

    @property
    def slug(self) -> str:
        return f"{self.org}/{self.repo}"

    @property
    def name(self) -> str:
        return f"{self.repo}/{self.path or '.'}" + (f"#{self.anchor}" if self.anchor else "")

    @property
    def url(self) -> str:
        kind = "blob" if self.path else "tree"
        url = f"https://github.com/{self.slug}/{kind}/{self.ref}/{self.path}"
        return url + (f"#{self.anchor}" if self.anchor else "")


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


def links(storage: str, org: str) -> list[Link]:
    """The page's links to the org's files and folders, each once, in page order."""
    found: dict[Link, None] = {}
    for repo, ref, path, anchor in re.findall(LINK.format(org=re.escape(org)), storage):
        path = urllib.parse.unquote(html.unescape(path)).rstrip("/")
        anchor = urllib.parse.unquote(html.unescape(anchor))
        if path not in SECTIONED or LINE_ANCHOR.fullmatch(anchor):
            anchor = ""
        found[Link(org, repo, urllib.parse.unquote(ref), path, anchor.lower())] = None
    return list(found)


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: its text lowercased, punctuation dropped, spaces as -."""
    text = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", heading).lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def sections(markdown: str) -> dict[str, str]:
    """Each heading's slug and its section's text, subsections included; a repeated slug gets
    -1, -2, as on GitHub. A # line in a fenced code block is no heading."""
    lines = markdown.splitlines()
    heads: list[tuple[int, int, str]] = []  # line, level, slug
    seen: dict[str, int] = {}
    fenced = False
    for n, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (m := HEADING.fullmatch(line)):
            base = slug(m[2])
            count = seen.get(base, 0)
            seen[base] = count + 1
            heads.append((n, len(m[1]), f"{base}-{count}" if count else base))
    found = {}
    for i, (start, level, name) in enumerate(heads):
        end = next((n for n, lv, _ in heads[i + 1 :] if lv <= level), len(lines))
        found[name] = "\n".join(lines[start:end])
    return found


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


def confluence_pages(fetch: Fetch, cloud_id: str, auth: str, space: str, org: str) -> list[Page]:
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
                    links=links(page["body"]["storage"]["value"], org),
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
    files: dict[tuple[str, str, str], dict[str, str]] = {}

    def headings(repo: str, ref: str, path: str) -> dict[str, str]:
        if (repo, ref, path) not in files:
            query = urllib.parse.urlencode({"ref": ref})
            try:
                body = fetch(
                    f"{GITHUB}/repos/{repo}/contents/{urllib.parse.quote(path)}?{query}",
                    headers,
                )
            except ApiError as error:
                if error.status != 404:
                    raise
                files[repo, ref, path] = {}  # the file isn't there at that commit
                return files[repo, ref, path]
            files[repo, ref, path] = sections(base64.b64decode(body["content"]).decode())
        return files[repo, ref, path]

    def exists(link: Link) -> bool:
        key = (link.slug, link.ref)
        if key not in trees:
            try:
                tree = fetch(f"{GITHUB}/repos/{key[0]}/git/trees/{key[1]}?recursive=1", headers)
                trees[key] = {""} | {entry["path"] for entry in tree["tree"]}
            except ApiError as error:
                if error.status not in (404, 409, 422):
                    raise
                trees[key] = None  # the repo or the ref is gone
        paths = trees[key]
        return paths is not None and link.path in paths

    def changed(link: Link, since: str) -> list[dict[str, Any]]:
        if link.path in SECTIONED and not link.anchor:
            return []
        file = link.file
        if file not in commits:
            earliest = min((p.edited for p in pages if file in {x.file for x in p.links}), key=when)
            query = urllib.parse.urlencode(
                {"sha": link.ref, "path": link.path, "since": earliest, "per_page": PER_PAGE}
            )
            commits[file] = fetch(f"{GITHUB}/repos/{link.slug}/commits?{query}", headers)
        found = [c for c in commits[file] if when(c["commit"]["committer"]["date"]) > when(since)]
        if found and link.anchor:
            query = urllib.parse.urlencode(
                {"sha": link.ref, "path": link.path, "until": since, "per_page": 1}
            )
            before = fetch(f"{GITHUB}/repos/{link.slug}/commits?{query}", headers)
            old = headings(link.slug, before[0]["sha"], link.path) if before else {}
            if old.get(link.anchor) == headings(link.slug, link.ref, link.path)[link.anchor]:
                return []
            # Only the commits after which the section reads differently (PT-249). With the
            # page full, the oldest fetched commit's parent is unknown: start from it instead.
            walk, previous = found, old.get(link.anchor)
            if len(commits[file]) == PER_PAGE and found[-1] is commits[file][-1]:
                walk = found[:-1]
                previous = headings(link.slug, found[-1]["sha"], link.path).get(link.anchor)
            kept = []
            for commit in reversed(walk):  # GitHub lists them newest first
                text = headings(link.slug, commit["sha"], link.path).get(link.anchor)
                if text != previous:
                    kept.append(commit)
                previous = text
            return kept[::-1]
        return found

    entries: list[str] = []
    stale = dead = 0
    for page in sorted(pages, key=lambda p: p.title):
        gone = [
            link
            for link in page.links
            if not exists(link)
            or (link.anchor and link.anchor not in headings(link.slug, link.ref, link.path))
        ]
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
            lines.append(f"- changed: [{link.name}]({link.url}): {shown}{more}")
        lines += [f"- dead: [{link.name}]({link.url})" for link in gone]
        entries.append("\n".join(lines))

    head = (
        f"{len(pages)} pages read: {stale} with linked files changed since their last edit, "
        f"{dead} with dead links. Fix a page with `/platform-wiki` (RUNBOOK, The weekly wiki "
        "drift check)."
    )
    return "\n\n".join([head, *entries]) + "\n", stale, dead


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--org", required=True, help="platform.yaml's github.org")
    parser.add_argument("--space", default="PLAT")
    parser.add_argument("--out", help="write the report here instead of printing it")
    args = parser.parse_args()

    try:
        return run(args.space, args.org, args.out)
    except ApiError as error:
        print(error, file=sys.stderr)
        return 2


def run(space: str, org: str, out_path: str | None) -> int:
    auth = base64.b64encode(
        f"{os.environ['CONFLUENCE_EMAIL']}:{os.environ['CONFLUENCE_API_TOKEN']}".encode()
    ).decode()
    pages = confluence_pages(fetch_json, os.environ["CONFLUENCE_CLOUD_ID"], auth, space, org)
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
