"""The Skills tab over the catalog scripts/gen_skill_catalog.py wrote on 2026-12-10
(tests/fixtures/catalog.json, served by tests/conftest.py's `catalog`): one agent, fourteen
skills, each with a stage. Each test changes one thing."""

import asyncio
import html
from typing import Any

from fastapi.testclient import TestClient

from app import refresh, skills
from app.main import app
from tests import test_status
from tests.conftest import GitHub

cluster = test_status.cluster  # the monitors' recording behind the page's shell
P = "platform-"


def read() -> dict[str, Any]:
    return asyncio.run(skills.read())


def page() -> str:
    response = TestClient(app).get("/skills")
    assert response.status_code == 200
    return html.unescape(response.text)


def test_it_reads_main_on_github(catalog: GitHub) -> None:
    read()
    assert str(catalog.requests[0].url) == (
        "https://raw.githubusercontent.com/easypeasyops/platform/main/.claude/catalog.json"
    )


def lanes(view: dict[str, Any]) -> list[tuple[str, list[str]]]:
    return [(lane["title"], [c["label"] for c in lane["cards"]]) for lane in view["lanes"]]


def test_a_lane_per_stage_in_the_order_of_work() -> None:
    view = read()["skills"]
    assert view["counts"] == {"skills": 14, "agents": 1}
    assert lanes(view) == [
        ("Plan", ["board", "ideas", "ticket"]),
        ("Build", ["ci-failure", "lock-move", "ticket-work"]),
        ("Ship", ["chart-pin", "gke-run", "release"]),
        ("Run & fix", ["howto", "pod-refused", "request-trace", "rollback"]),
        ("Document", ["wiki"]),
    ]


def test_a_skill_without_a_known_stage_lands_in_other(catalog: GitHub) -> None:
    by_name = {e["name"]: e for e in catalog.body["entries"]}
    del by_name[P + "wiki"]["stage"]  # a catalog from before stages
    by_name[P + "gke-run"]["stage"] = "later"
    view = read()["skills"]
    assert lanes(view)[-2:] == [
        ("Run & fix", ["howto", "pod-refused", "request-trace", "rollback"]),
        ("Other", ["gke-run", "wiki"]),
    ]


def test_a_card_says_what_starts_it_and_where_it_hands_off() -> None:
    view = read()["skills"]
    cards = {c["name"]: c for lane in view["lanes"] for c in lane["cards"]}
    release = cards[P + "release"]
    assert release["triggers"] == ["release the chart", "cut a chart release", "release 0.3.0"]
    assert len(release["more"]) == 5
    assert [t["label"] for t in release["then"]] == ["chart-pin", "ticket"]
    assert release["source"] == (
        "https://github.com/easypeasyops/platform/blob/main/.claude/skills/platform-release/SKILL.md"
    )
    (agent,) = view["agents"]
    assert agent["name"] == P + "devops-engineer"
    assert len(agent["then"]) == 8


def test_a_name_not_in_the_catalog_is_not_a_chip(catalog: GitHub) -> None:
    by_name = {e["name"]: e for e in catalog.body["entries"]}
    by_name[P + "wiki"]["uses"].append("gone")
    (wiki,) = read()["skills"]["lanes"][-1]["cards"]
    assert wiki["then"] == []


def test_github_answering_404(catalog: GitHub) -> None:
    catalog.status = 404
    assert read()["error"] == "GitHub answered 404"
    text = page()
    assert 'The skills catalog is unknown: <span class="mono">GitHub answered 404</span>' in text
    assert "a minute after a failure" in text


def test_not_a_catalog(catalog: GitHub) -> None:
    catalog.body = {"entries": [{"name": "x", "kind": "tool"}]}
    answer = read()
    assert answer["skills"] is None
    assert answer["error"].startswith("not a skills catalog: ValueError")


def test_read_once_a_day(catalog: GitHub) -> None:
    """A page gets the cached answer; once it is a day old, it still does, at once, and the
    read it started behind it brings the change."""

    async def loads() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        first = await skills.read()
        catalog.body["entries"][0]["summary"] = "Changed."
        cached = await skills.read()
        assert len(catalog.requests) == 1
        assert skills._cache
        skills._cache = (0.0, skills._cache[1])  # a day has passed
        stale = await skills.read()
        await refresh.settle()
        return first, cached, stale, await skills.read()

    first, cached, stale, fresh = asyncio.run(loads())
    assert cached is first and stale is first
    assert len(catalog.requests) == 2
    assert fresh["skills"]["agents"][0]["summary"] == "Changed."


def test_the_page() -> None:
    text = page()
    assert '<a href="/skills" aria-current="page">Skills</a>' in text
    assert "1 agent, 14 skills" in text
    assert "<svg" not in text.split('<section class="panel"', 1)[1]  # no drawing
    assert '<h3 id="lane-ship">Ship <span>· release and promote</span></h3>' in text
    assert '<article class="card" id="skill-platform-chart-pin">' in text
    assert "<li>pin staging to 1.5.0</li>" in text
    assert 'Then → <a href="#skill-platform-chart-pin">chart-pin</a>' in text
    assert "<summary>5 more</summary>" in text
    assert 'Can run: <a href="#skill-platform-board">board</a>' in text
    # base.html styles .board and .lane for the history: they would squeeze the stages.
    assert '<section class="stage"' in text
    assert 'class="lane"' not in text and 'class="board"' not in text


def test_the_page_shows_skills_while_the_cluster_does_not_answer(
    cluster: test_status.Cluster,
) -> None:
    cluster.down = {"namespaces", "targets", "alerts"}
    text = page()
    assert 'class="summary"' not in text  # the cluster's part of the page is unknown
    assert '<article class="card" id="skill-platform-wiki">' in text
