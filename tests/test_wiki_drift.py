"""scripts/wiki-drift.py (PT-222): the PLAT pages whose linked repo files changed after the page's
last edit, and their dead links. Confluence v2 responses are fixtures (tests/wiki-drift/), GitHub
is a fake; nothing reaches the network.
"""

import base64
import importlib.util
import json
import re
import sys
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests/wiki-drift"
_spec = importlib.util.spec_from_file_location("wiki_drift", ROOT / "scripts/wiki-drift.py")
assert _spec
assert _spec.loader
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)
Fetch = Callable[[str, dict[str, str]], Any]

BASE = "https://api.atlassian.com/ex/confluence/cloud-1"
EMAIL = "ci-bot@example.invalid"
API_TOKEN = "fake-confluence-token-0000"  # noqa: S105 (a fake)
GH_TOKEN = "fake-github-token-0000"  # noqa: S105 (a fake)
ORG = "easypeasyops"  # the fixtures' org, as --org passes platform.yaml's
EDIT = "2026-12-01T09:00:00.000Z"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def commit(sha: str, message: str, date: str = "2026-12-03T10:00:00Z") -> dict[str, Any]:
    return {
        "sha": sha,
        "html_url": f"https://github.com/easypeasyops/platform/commit/{sha}",
        "commit": {"message": message, "committer": {"date": date}},
    }


def page(
    title: str, *paths: str, edited: str = EDIT, repo: str = "platform", ref: str = "main"
) -> Any:
    return wd.Page(
        title=title,
        url=f"https://example.atlassian.net/wiki/{title}",
        edited=edited,
        links=[wd.Link(ORG, repo, ref, *link_parts(path)) for path in paths],
    )


def link_parts(path: str) -> tuple[str, ...]:
    """`docs/A.md#x` -> ("docs/A.md", "x"); a path without `#` -> (path,)."""
    return tuple(path.split("#")) if "#" in path else (path,)


class FakeApi:
    """GitHub's tree, commits and contents endpoints: `trees[(repo, ref)]` is a list of paths or
    the HTTP status to refuse with; `commits[(repo, path)]` the commits of a path, newest first
    (only those dated <= `until` when asked); `files[(repo, ref, path)]` a file's text."""

    def __init__(
        self,
        trees: dict[tuple[str, str], list[str] | int] | None = None,
        commits: dict[tuple[str, str], list[dict[str, Any]]] | None = None,
        files: dict[tuple[str, str, str], str] | None = None,
    ) -> None:
        self.trees = trees or {}
        self.commits = commits or {}
        self.files = files or {}
        self.calls: list[str] = []

    def __call__(self, url: str, headers: dict[str, str]) -> Any:
        self.calls.append(url)
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if m := re.fullmatch(r"/repos/easypeasyops/([^/]+)/git/trees/([^/]+)", parsed.path):
            tree = self.trees.get((m[1], m[2]), 404)
            if isinstance(tree, int):
                raise wd.ApiError(tree, url)
            return {"tree": [{"path": p} for p in tree]}
        if m := re.fullmatch(r"/repos/easypeasyops/([^/]+)/commits", parsed.path):
            found = self.commits.get((m[1], query["path"][0]), [])
            if until := query.get("until"):
                found = [c for c in found if c["commit"]["committer"]["date"] <= until[0]]
            return found
        if m := re.fullmatch(r"/repos/easypeasyops/([^/]+)/contents/(.+)", parsed.path):
            text = self.files.get((m[1], query["ref"][0], m[2]))
            if text is None:
                raise wd.ApiError(404, url)
            return {"content": base64.b64encode(text.encode()).decode(), "encoding": "base64"}
        raise AssertionError(f"unexpected request {url}")


# --- links() -------------------------------------------------------------------------------


def test_links_from_a_real_shaped_page() -> None:
    storage = fixture("pages-1.json")["results"][0]["body"]["storage"]["value"]
    assert wd.links(storage, ORG) == [
        wd.Link(ORG, "platform", "main", "docs/RUNBOOK.md"),  # #L anchor dropped
        wd.Link(ORG, "platform", "main", "docs/DESIGN.md", "design-goals"),  # #heading anchor kept
        wd.Link(ORG, "platform", "main", "deploy/policies"),  # a folder (tree) is kept
    ]  # the ?plain=1 duplicate once, no other-org, /pull/ or Confluence link


def test_link_to_a_folder_has_no_blob_kind_and_a_root_link_is_empty_path() -> None:
    found = wd.links(
        '<a href="https://github.com/easypeasyops/platform/tree/v1.2.0/">root</a>'
        '<a href="https://github.com/easypeasyops/platform/tree/main/deploy/">dir</a>',
        ORG,
    )
    assert found == [
        wd.Link(ORG, "platform", "v1.2.0", ""),
        wd.Link(ORG, "platform", "main", "deploy"),
    ]
    assert found[0].url.endswith("/tree/v1.2.0/")


def test_links_keep_page_order_and_decode_paths() -> None:
    found = wd.links(
        '<a href="https://github.com/easypeasyops/b/blob/main/z.md">z</a>'
        '<a href="https://github.com/easypeasyops/a/blob/main/my%20doc.md?x=1">a</a>'
        '<a href="https://github.com/easypeasyops/b/blob/main/z.md#top">z again</a>',
        ORG,
    )
    assert found == [wd.Link(ORG, "b", "main", "z.md"), wd.Link(ORG, "a", "main", "my doc.md")]


def test_links_keep_an_anchor_to_a_sectioned_file_as_a_different_link_but_not_a_line() -> None:
    base = "https://github.com/easypeasyops/platform/blob/main/docs/"
    found = wd.links(
        f'<a href="{base}RUNBOOK.md#Tear-it-all-down">a</a><a href="{base}RUNBOOK.md#L10-L20">b</a>'
        f'<a href="{base}RUNBOOK.md#kubectl-access">c</a><a href="{base}OTHER.md#top">d</a>',
        ORG,
    )
    assert [(link.path, link.anchor) for link in found] == [
        ("docs/RUNBOOK.md", "tear-it-all-down"),
        ("docs/RUNBOOK.md", ""),
        ("docs/RUNBOOK.md", "kubectl-access"),
        ("docs/OTHER.md", ""),
    ]
    assert found[0].url == f"{base}RUNBOOK.md#tear-it-all-down"


# --- sections() ----------------------------------------------------------------------------


def test_sections_slug_headings_skip_fenced_comments_and_number_repeats() -> None:
    found = wd.sections(
        "# Top\n## Tear it all down\nbody\n```bash\n# comment\n```\n"
        "### `kubectl` access (read only)\nx\n### Bootstrap\na\n### Bootstrap\nb\n"
        "## See [the docs](https://x.invalid)\nlast\n"
    )
    assert list(found) == [
        "top",
        "tear-it-all-down",
        "kubectl-access-read-only",
        "bootstrap",
        "bootstrap-1",
        "see-the-docs",
    ]
    assert "# comment" in found["tear-it-all-down"]  # a subsection belongs to its parent
    assert "### Bootstrap" in found["tear-it-all-down"]
    assert "last" not in found["tear-it-all-down"]  # the next ## ends it
    assert "a" in found["bootstrap"]
    assert "b\n" not in found["bootstrap"]
    assert "b" in found["bootstrap-1"]


# --- confluence_pages() --------------------------------------------------------------------


def test_confluence_pages_follow_next_cursor_with_basic_auth() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    next_url = "/wiki/api/v2/spaces/98765/pages?body-format=storage&limit=100&cursor=abc123"

    def fetch(url: str, headers: dict[str, str]) -> Any:
        calls.append((url, headers))
        if url == f"{BASE}/wiki/api/v2/spaces?keys=PLAT":
            return fixture("spaces.json")
        if url == f"{BASE}/wiki/api/v2/spaces/98765/pages?body-format=storage&limit=100":
            return fixture("pages-1.json")
        if url == BASE + next_url:
            return fixture("pages-2.json")
        raise AssertionError(f"unexpected request {url}")

    pages = wd.confluence_pages(fetch, "cloud-1", "QUJD", "PLAT", ORG)

    assert [p.title for p in pages] == ["Runbook map", "Alerts", "Chart notes"]
    assert pages[0].url == "https://example.atlassian.net/wiki/spaces/PLAT/pages/1001/Runbook+map"
    assert pages[2].url == "https://example.atlassian.net/wiki/spaces/PLAT/pages/1003/Chart+notes"
    assert pages[0].edited == "2026-12-01T09:00:00.000Z"
    assert pages[2].links == [wd.Link(ORG, "platform", "main", "charts/service/values.yaml")]
    assert len(calls) == 3
    assert all(headers == {"Authorization": "Basic QUJD"} for _, headers in calls)


def test_confluence_pages_without_the_space_exits() -> None:
    with pytest.raises(SystemExit, match="no space NOPE"):
        wd.confluence_pages(lambda url, headers: {"results": []}, "cloud-1", "QUJD", "NOPE", ORG)


# --- report() ------------------------------------------------------------------------------


def test_a_file_changed_since_the_edit_is_reported_with_short_sha_and_backticked_subject() -> None:
    api = FakeApi(
        trees={("platform", "main"): ["docs", "docs/OTHER.md"]},
        commits={("platform", "docs/OTHER.md"): [commit("abcdef1234567890", "Fix the runbook")]},
    )
    text, stale, dead = wd.report([page("Map", "docs/OTHER.md")], api, GH_TOKEN)

    assert (stale, dead) == (1, 0)
    assert text.startswith("1 pages read: 1 with linked files changed since their last edit, 0")
    assert "### [Map](https://example.atlassian.net/wiki/Map)" in text
    assert "Last edited 2026-12-01." in text
    assert (
        "- changed: [platform/docs/OTHER.md]"
        "(https://github.com/easypeasyops/platform/blob/main/docs/OTHER.md): "
        "[abcdef1](https://github.com/easypeasyops/platform/commit/abcdef1234567890) "
        "`Fix the runbook`"
    ) in text


def test_commit_before_the_edit_shows_only_for_the_page_edited_earlier() -> None:
    api = FakeApi(
        trees={("platform", "main"): ["docs/OTHER.md"]},
        commits={
            ("platform", "docs/OTHER.md"): [
                commit("1111111", "Between the edits", "2026-11-25T10:00:00Z")
            ]
        },
    )
    early = page("Early", "docs/OTHER.md", edited="2026-11-20T09:00:00.000Z")
    late = page("Late", "docs/OTHER.md", edited="2026-12-01T09:00:00.000Z")

    text, stale, dead = wd.report([late, early], api, GH_TOKEN)

    assert (stale, dead) == (1, 0)
    assert "### [Early]" in text
    assert "Late" not in text
    assert len([c for c in api.calls if "/commits?" in c]) == 1  # asked once, for the earlier edit
    assert "since=2026-11-20T09%3A00%3A00.000Z" in next(c for c in api.calls if "/commits?" in c)


def runbook_api() -> FakeApi:
    """RUNBOOK.md edited after the page (12-03, now) and before it (11-30, `beef000`)."""
    runbook = "docs/RUNBOOK.md"
    return FakeApi(
        trees={("platform", "main"): ["docs", runbook]},
        commits={
            ("platform", runbook): [
                commit("abcdef1234567", "Edit the runbook"),
                commit("beef000", "Older", "2026-11-30T00:00:00Z"),
            ]
        },
        files={
            ("platform", "main", runbook): (FIXTURES / "runbook-after.md").read_text(),
            ("platform", "abcdef1234567", runbook): (FIXTURES / "runbook-after.md").read_text(),
            ("platform", "beef000", runbook): (FIXTURES / "runbook-before.md").read_text(),
        },
    )


def test_only_the_commits_that_changed_the_linked_section_are_listed() -> None:
    """PT-249: of three commits since the edit, the middle one changed another section."""
    runbook = "docs/RUNBOOK.md"
    text_at = {
        "old0000": "## Access\n\nOld.\n\n## Other\n\nA.\n",
        "in00001": "## Access\n\nNew.\n\n## Other\n\nA.\n",
        "out0002": "## Access\n\nNew.\n\n## Other\n\nB.\n",
        "in00003": "## Access\n\nNewer.\n\n## Other\n\nB.\n",
    }
    api = FakeApi(
        trees={("platform", "main"): ["docs", runbook]},
        commits={
            ("platform", runbook): [
                commit("in00003", "Access again", "2026-12-05T00:00:00Z"),
                commit("out0002", "Only Other", "2026-12-04T00:00:00Z"),
                commit("in00001", "Access", "2026-12-03T00:00:00Z"),
                commit("old0000", "Before the edit", "2026-11-30T00:00:00Z"),
            ]
        },
        files={("platform", "main", runbook): text_at["in00003"]}
        | {("platform", sha, runbook): text for sha, text in text_at.items()},
    )
    text, stale, _ = wd.report([page("Map", "docs/RUNBOOK.md#access")], api, GH_TOKEN)

    assert stale == 1
    assert "in00003" in text
    assert "in00001" in text
    assert "out0002" not in text


def test_a_runbook_change_outside_the_linked_section_does_not_flag_the_page() -> None:
    api = runbook_api()
    text, stale, dead = wd.report([page("Map", "docs/RUNBOOK.md#tear-it-all-down")], api, GH_TOKEN)

    assert (stale, dead) == (0, 0)
    assert "Map" not in text
    assert any("until=2026-12-01T09%3A00%3A00.000Z" in c for c in api.calls)


def test_a_runbook_change_inside_the_linked_section_flags_the_page() -> None:
    text, stale, dead = wd.report([page("Map", "docs/RUNBOOK.md#access")], runbook_api(), GH_TOKEN)

    assert (stale, dead) == (1, 0)
    assert (
        "- changed: [platform/docs/RUNBOOK.md#access]"
        "(https://github.com/easypeasyops/platform/blob/main/docs/RUNBOOK.md#access): "
        "[abcdef1](https://github.com/easypeasyops/platform/commit/abcdef1234567) "
        "`Edit the runbook`"
    ) in text


def test_a_renamed_heading_is_a_dead_anchor_without_a_commits_request() -> None:
    api = runbook_api()
    text, stale, dead = wd.report([page("Map", "docs/RUNBOOK.md#old-name")], api, GH_TOKEN)

    assert (stale, dead) == (0, 1)
    assert (
        "- dead: [platform/docs/RUNBOOK.md#old-name]"
        "(https://github.com/easypeasyops/platform/blob/main/docs/RUNBOOK.md#old-name)"
    ) in text
    assert not [c for c in api.calls if "/commits?" in c]


def test_a_runbook_link_without_an_anchor_is_never_changed() -> None:
    text, stale, dead = wd.report([page("Map", "docs/RUNBOOK.md")], runbook_api(), GH_TOKEN)

    assert (stale, dead) == (0, 0)
    assert "Map" not in text


def test_a_path_missing_from_the_tree_is_dead_and_not_asked_for_commits() -> None:
    api = FakeApi(trees={("platform", "main"): ["docs/RUNBOOK.md"]})
    text, stale, dead = wd.report([page("Map", "docs/GONE.md")], api, GH_TOKEN)

    assert (stale, dead) == (0, 1)
    assert (
        "- dead: [platform/docs/GONE.md]"
        "(https://github.com/easypeasyops/platform/blob/main/docs/GONE.md)"
    ) in text
    assert not [c for c in api.calls if "/commits?" in c]


def test_a_folder_in_the_tree_and_the_repo_root_are_alive() -> None:
    api = FakeApi(trees={("platform", "main"): ["deploy", "deploy/policies"]})
    text, stale, dead = wd.report([page("Map", "deploy", "")], api, GH_TOKEN)

    assert (stale, dead) == (0, 0)
    assert "###" not in text


@pytest.mark.parametrize("status", [404, 409, 422])
def test_a_gone_repo_or_ref_marks_every_link_to_it_dead_with_one_tree_request(status: int) -> None:
    api = FakeApi(trees={("platform", "old-branch"): status})
    p = page("Map", "a.md", "b.md", ref="old-branch")
    text, stale, dead = wd.report([p], api, GH_TOKEN)

    assert (stale, dead) == (0, 1)  # one page, two dead links
    assert text.count("- dead:") == 2
    assert len([c for c in api.calls if "/git/trees/" in c]) == 1


@pytest.mark.parametrize("status", [401, 403, 500])
def test_other_api_errors_propagate(status: int) -> None:
    api = FakeApi(trees={("platform", "main"): status})
    with pytest.raises(wd.ApiError) as raised:
        wd.report([page("Map", "a.md")], api, GH_TOKEN)
    assert raised.value.status == status
    assert str(raised.value) == (
        f"HTTP {status} from GET https://api.github.com/repos/easypeasyops/platform/git/trees/main"
    )


def test_counts_are_pages_not_links() -> None:
    api = FakeApi(
        trees={("platform", "main"): ["a.md", "b.md"]},
        commits={
            ("platform", "a.md"): [commit("aaaaaaa", "A")],
            ("platform", "b.md"): [commit("bbbbbbb", "B")],
        },
    )
    pages = [page("One", "a.md", "b.md", "x.md", "y.md"), page("Two", "a.md")]
    text, stale, dead = wd.report(pages, api, GH_TOKEN)

    assert (stale, dead) == (2, 1)
    assert text.count("- changed:") == 3
    assert text.count("- dead:") == 2
    assert text.startswith("2 pages read: 2 with linked files changed since their last edit, 1 w")


def test_a_clean_page_does_not_appear() -> None:
    api = FakeApi(
        trees={("platform", "main"): ["a.md", "b.md"]},
        commits={("platform", "b.md"): [commit("bbbbbbb", "B", "2026-11-01T00:00:00Z")]},
    )
    text, stale, dead = wd.report([page("Clean", "a.md", "b.md")], api, GH_TOKEN)

    assert (stale, dead) == (0, 0)
    assert "Clean" not in text
    assert text.startswith("1 pages read: 0 with linked files changed")


def test_more_than_five_commits_say_and_n_more() -> None:
    many = [commit(f"{i}abcdef", f"Change {i}") for i in range(8)]
    api = FakeApi(trees={("platform", "main"): ["a.md"]}, commits={("platform", "a.md"): many})
    text, _, _ = wd.report([page("Map", "a.md")], api, GH_TOKEN)

    assert "`Change 4`" in text
    assert "`Change 5`" not in text
    assert text.rstrip().endswith("`Change 4` and 3 more")


def test_five_commits_have_no_more_suffix() -> None:
    five = [commit(f"{i}abcdef", f"Change {i}") for i in range(5)]
    api = FakeApi(trees={("platform", "main"): ["a.md"]}, commits={("platform", "a.md"): five})
    text, _, _ = wd.report([page("Map", "a.md")], api, GH_TOKEN)

    assert "more" not in text.split("Last edited", 1)[1]


def test_a_mention_or_issue_number_in_a_subject_ends_up_inside_backticks() -> None:
    api = FakeApi(
        trees={("platform", "main"): ["a.md"]},
        commits={
            ("platform", "a.md"): [
                commit("1234567", "PT-1: thanks @octocat, closes #12\n\nbody @other #13"),
                commit("2345678", "use `kubectl` here"),
            ]
        },
    )
    text, _, _ = wd.report([page("Map", "a.md")], api, GH_TOKEN)

    assert "`PT-1: thanks @octocat, closes #12`" in text
    assert "@other" not in text  # only the first line
    assert "`use 'kubectl' here`" in text  # a backtick in a subject can't close the span
    assert re.sub(r"`[^`]*`", "", text).count("@") == 0
    assert "#12" not in re.sub(r"`[^`]*`", "", text)


def test_the_token_is_sent_as_bearer_only_when_set() -> None:
    seen: list[dict[str, str]] = []

    def fetch(url: str, headers: dict[str, str]) -> Any:
        seen.append(headers)
        return {"tree": [{"path": "a.md"}]} if "/git/trees/" in url else []

    wd.report([page("Map", "a.md")], fetch, GH_TOKEN)
    wd.report([page("Map", "a.md")], fetch, "")

    assert seen[0] == {"Authorization": f"Bearer {GH_TOKEN}"}
    assert seen[-1] == {}


def test_api_error_message_has_status_and_endpoint_without_query() -> None:
    error = wd.ApiError(403, "https://api.atlassian.com/ex/confluence/c/wiki?cursor=secret")
    assert str(error) == "HTTP 403 from GET https://api.atlassian.com/ex/confluence/c/wiki"


# --- main() --------------------------------------------------------------------------------


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The credentials as a workflow sets them, and a GITHUB_OUTPUT file."""
    output = tmp_path / "github_output"
    monkeypatch.setenv("CONFLUENCE_CLOUD_ID", "cloud-1")
    monkeypatch.setenv("CONFLUENCE_EMAIL", EMAIL)
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", API_TOKEN)
    monkeypatch.setenv("GH_TOKEN", GH_TOKEN)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["wiki-drift.py", "--org", ORG])
    return output


def confluence_and_github(github: FakeApi) -> Fetch:
    def fetch(url: str, headers: dict[str, str]) -> Any:
        if url.startswith(BASE):
            if "/spaces?keys=" in url:
                return fixture("spaces.json")
            return fixture("pages-2.json" if "cursor=" in url else "pages-1.json")
        return github(url, headers)

    return fetch


def test_main_exits_1_on_drift_prints_the_report_and_writes_outputs(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    github = FakeApi(
        trees={("platform", "main"): ["docs/RUNBOOK.md", "docs/DESIGN.md", "deploy/policies"]},
        commits={("platform", "deploy/policies"): [commit("abcdef1234567", "Fix policy")]},
        files={("platform", "main", "docs/DESIGN.md"): "# Design\n\n## Design goals\n\nx\n"},
    )
    monkeypatch.setattr(wd, "fetch_json", confluence_and_github(github))

    assert wd.main() == 1

    out = capsys.readouterr().out
    assert out.startswith("3 pages read: 1 with linked files changed since their last edit, 2 w")
    assert "### [Alerts]" in out
    assert "- dead: [platform/docs/GONE.md]" in out
    assert "charts/service/values.yaml" in out  # a page from the second result page
    assert env.read_text() == "stale=1\ndead=2\n"


def test_main_exits_0_when_clean(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    every = ["docs/RUNBOOK.md", "docs/DESIGN.md", "docs/GONE.md", "deploy/policies"]
    github = FakeApi(
        trees={("platform", "main"): [*every, "charts/service/values.yaml"]},
        files={("platform", "main", "docs/DESIGN.md"): "## Design goals\n"},
    )
    monkeypatch.setattr(wd, "fetch_json", confluence_and_github(github))

    assert wd.main() == 0

    assert capsys.readouterr().out.startswith("3 pages read: 0 with linked files changed")
    assert env.read_text() == "stale=0\ndead=0\n"


def test_main_appends_to_github_output(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env.write_text("earlier=1\n")
    monkeypatch.setattr(wd, "fetch_json", confluence_and_github(FakeApi()))

    wd.main()

    assert env.read_text() == "earlier=1\nstale=0\ndead=3\n"


def test_main_out_writes_the_report_to_the_file(
    env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    target = tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", ["wiki-drift.py", "--org", ORG, "--out", str(target)])
    monkeypatch.setattr(wd, "fetch_json", confluence_and_github(FakeApi()))

    assert wd.main() == 1  # every link is dead: the tree 404s

    assert capsys.readouterr().out == ""
    assert target.read_text().startswith("3 pages read: 0 with linked files changed")
    assert "- dead:" in target.read_text()


@pytest.mark.parametrize("where", ["confluence", "github"])
def test_main_exits_2_on_an_api_error_naming_status_and_endpoint_but_no_credential(
    env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    def fetch(url: str, headers: dict[str, str]) -> Any:
        assert "Authorization" in headers
        if where == "confluence" or "/git/trees/" in url:
            raise wd.ApiError(403, url + "&cursor=hidden")
        return fixture("spaces.json") if "/spaces?keys=" in url else fixture("pages-2.json")

    monkeypatch.setattr(wd, "fetch_json", fetch)

    assert wd.main() == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("HTTP 403 from GET https://")
    assert "hidden" not in captured.err
    basic = base64.b64encode(f"{EMAIL}:{API_TOKEN}".encode()).decode()
    for secret in (EMAIL, API_TOKEN, GH_TOKEN, basic):
        assert secret not in captured.out + captured.err


def test_a_full_page_of_commits_starts_from_its_oldest_not_the_edit() -> None:
    """PT-249: 100 commits fetched, older ones not; the oldest fetched has no known parent."""
    runbook = "docs/RUNBOOK.md"
    shas = [f"c{n:06d}" for n in range(wd.PER_PAGE)]  # c000000 oldest
    text = dict.fromkeys(shas, "## Access\n\nSame.\n")
    text["c000099"] = "## Access\n\nChanged.\n"
    api = FakeApi(
        trees={("platform", "main"): ["docs", runbook]},
        commits={
            ("platform", runbook): [
                commit(
                    sha, f"edit {sha}", f"2026-12-{3 + n // 50:02d}T{n % 24:02d}:{n % 60:02d}:00Z"
                )
                for n, sha in reversed(list(enumerate(shas)))
            ]
        },
        files={("platform", "main", runbook): text["c000099"]}
        | {("platform", sha, runbook): t for sha, t in text.items()},
    )
    out, stale, _ = wd.report([page("Map", "docs/RUNBOOK.md#access")], api, GH_TOKEN)

    assert stale == 1
    assert "c000099" in out
    assert "c000000" not in out  # it changed nothing after its own text; its parent is unknown


def test_a_commit_where_the_file_is_gone_is_listed_not_fatal() -> None:
    """PT-249: the contents call 404s at a commit that removed the file; it's a change."""
    runbook = "docs/RUNBOOK.md"
    api = FakeApi(
        trees={("platform", "main"): ["docs", runbook]},
        commits={
            ("platform", runbook): [
                commit("back003", "Restored", "2026-12-05T00:00:00Z"),
                commit("gone002", "Removed", "2026-12-04T00:00:00Z"),
                commit("old0000", "Before the edit", "2026-11-30T00:00:00Z"),
            ]
        },
        files={
            ("platform", "main", runbook): "## Access\n\nNew.\n",
            ("platform", "back003", runbook): "## Access\n\nNew.\n",
            ("platform", "old0000", runbook): "## Access\n\nOld.\n",
        },
    )
    out, stale, dead = wd.report([page("Map", "docs/RUNBOOK.md#access")], api, GH_TOKEN)

    assert (stale, dead) == (1, 0)
    assert "gone002" in out
    assert "back003" in out
