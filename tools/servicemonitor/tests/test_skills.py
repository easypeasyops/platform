"""The Skills tab over the catalog scripts/gen_skill_catalog.py wrote on 2026-12-02
(tests/fixtures/catalog.json, served by tests/conftest.py's `catalog`): one agent, eleven
skills. Each test changes one thing."""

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


def test_skills_that_name_each_other_are_grouped() -> None:
    view = read()["skills"]
    assert view["counts"] == {"skills": 11, "agents": 1}
    assert [(s["title"], [c["name"] for c in s["cards"]]) for s in view["sections"]] == [
        ("Agents", [P + "devops-engineer"]),
        # The hub first: ticket names three of them.
        (
            f"Around {P}ticket",
            [P + "ticket", P + "board-plan", P + "ideas", P + "sprint-brief"],
        ),
        (
            f"Around {P}chart-pin",
            [P + "chart-pin", P + "chart-release", P + "servicemonitor-release"],
        ),
        (f"Around {P}ci-failure", [P + "ci-failure", P + "lock-move"]),
        ("On their own", [P + "gke-run", P + "wiki"]),
    ]


def test_a_card_says_what_it_uses_and_what_names_it() -> None:
    cards = {c["name"]: c for s in read()["skills"]["sections"] for c in s["cards"]}
    ticket = cards[P + "ticket"]
    assert ticket["uses"] == [P + "board-plan", P + "ideas", P + "sprint-brief"]
    assert ticket["named_by"] == [P + "board-plan", P + "devops-engineer", P + "ideas"]
    assert ticket["source"] == (
        "https://github.com/easypeasyops/platform/blob/main/.claude/skills/platform-ticket/SKILL.md"
    )
    assert cards[P + "devops-engineer"]["uses"] == [
        P + "board-plan",
        P + "ci-failure",
        P + "ticket",
    ]


def test_the_drawing() -> None:
    d = read()["skills"]["drawing"]
    boxes = {b["name"]: b for b in d["boxes"]}
    # The agent on top, a column per group under it, labels without the shared prefix.
    assert boxes[P + "devops-engineer"]["agent"]
    assert boxes[P + "devops-engineer"]["y"] < boxes[P + "ticket"]["y"]
    assert boxes[P + "ticket"]["x"] == boxes[P + "ideas"]["x"] != boxes[P + "chart-pin"]["x"]
    assert boxes[P + "wiki"]["label"] == "wiki"
    edges = {(e["from"], e["to"]) for e in d["edges"]}
    assert (P + "chart-release", P + "chart-pin") in edges
    assert (P + "chart-pin", P + "chart-release") in edges
    assert (P + "devops-engineer", P + "ci-failure") in edges
    assert len(edges) == 13  # every `uses` in the catalog


def test_a_name_not_in_the_catalog_is_not_drawn(catalog: GitHub) -> None:
    catalog.body["entries"][1]["uses"].append("gone")
    view = read()["skills"]
    assert "gone" not in {e["to"] for e in view["drawing"]["edges"]}
    assert "gone" not in view["sections"][1]["cards"][1]["uses"]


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
    assert fresh["skills"]["sections"][0]["cards"][0]["summary"] == "Changed."


def test_the_page() -> None:
    text = page()
    assert '<a href="/skills" aria-current="page">Skills</a>' in text
    assert "1 agent, 11 skills" in text
    assert '<article class="card" id="skill-platform-chart-pin">' in text
    assert '<a href="#skill-platform-chart-pin" tabindex="-1">' in text  # its box
    assert "<li>platform-chart-release names platform-chart-pin</li>" in text
    assert "Hands off to: " in text and "Named by: " in text
    assert "Release a new version of the service chart." in text


def test_the_page_shows_skills_while_the_cluster_does_not_answer(
    cluster: test_status.Cluster,
) -> None:
    cluster.down = {"namespaces", "targets", "alerts"}
    text = page()
    assert 'class="summary"' not in text  # the cluster's part of the page is unknown
    assert '<article class="card" id="skill-platform-wiki">' in text
