"""The Skills tab: the platform's Claude skills and agents, read from .claude/catalog.json on
`main` (scripts/gen_skill_catalog.py writes it, and CI fails on a stale one), so a skill
merged there shows here within a day, without a release.

Each entry's `uses` are the other skills and agents its text names: a skill handing off to
another, an agent using a skill. The skills that name each other (in either direction) form
a group; the drawing puts the agents on top and a column per group under them, skills that
name no other skill in a column of their own. Nothing here is hand-kept: a new skill lands
in its group by what it names.

A file that can't be fetched or read leaves the tab with one line saying why, never half a
catalog. Cached for a day; a failure for a minute.
"""

import os
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app import refresh, upstream

URL = os.environ.get(
    "SKILLS_URL",
    "https://raw.githubusercontent.com/easypeasyops/platform/main/.claude/catalog.json",
)
SOURCE = "https://github.com/easypeasyops/platform/blob/main/"
TTL = 86400.0
RETRY = 60.0
# The drawing, in its viewBox's units: boxes, the gaps between them, the agents' row.
BOX_W, BOX_H, COL_GAP, ROW_GAP, TOP, SKILLS_Y = 200, 34, 72, 14, 10, 110

transport: httpx.AsyncBaseTransport | None = None  # the tests' stand-in for the network
_cache: tuple[float, dict[str, Any]] | None = None  # (until when, the answer)


def _entries(body: Any) -> list[dict[str, Any]]:
    """The catalog's entries, checked. Raises KeyError, TypeError or ValueError on anything
    else."""
    entries = body["entries"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("no entries")
    for e in entries:
        if e["kind"] not in ("skill", "agent"):
            raise ValueError(f"{e['name']}: kind {e['kind']!r} is not skill or agent")
        if not all(isinstance(e[k], str) for k in ("name", "path", "summary")):
            raise TypeError(f"{e['name']!r}: name, path and summary must be text")
        if not isinstance(e["uses"], list):
            raise TypeError(f"{e['name']}: uses is not a list")
    return entries


def _groups(skills: list[dict[str, Any]]) -> tuple[list[list[str]], list[str]]:
    """The skills that name each other, a list per group (largest first), and those that
    name no other skill and that none names."""
    names = {s["name"] for s in skills}
    near: dict[str, set[str]] = {n: set() for n in names}
    for s in skills:
        for other in s["uses"]:
            if other in names:
                near[s["name"]].add(other)
                near[other].add(s["name"])
    seen: set[str] = set()
    groups = []
    for name in sorted(names):
        if name in seen or not near[name]:
            continue
        group, todo = set(), [name]
        while todo:
            n = todo.pop()
            if n not in group:
                group.add(n)
                todo.extend(near[n] - group)
        seen |= group
        # The most connected first, so the column starts from its hub.
        groups.append(sorted(group, key=lambda n: (-len(near[n]), n)))
    groups.sort(key=lambda g: (-len(g), g[0]))
    return groups, sorted(n for n in names if not near[n])


def _short(names: list[str]) -> dict[str, str]:
    """Each name without the prefix every name shares (platform-), for the drawing."""
    first, last = min(names), max(names)  # the shared prefix of these two is everyone's
    pairs = enumerate(zip(first, last, strict=False))
    shared = next((i for i, (a, b) in pairs if a != b), len(first))
    prefix = first[: first.rfind("-", 0, shared) + 1] if len(names) > 1 else ""
    return {n: n[len(prefix) :] or n for n in names}


def _drawing(
    agents: list[dict[str, Any]], columns: list[list[str]], uses: dict[str, list[str]]
) -> dict[str, Any]:
    width = COL_GAP + max(len(columns), len(agents), 1) * (BOX_W + COL_GAP)
    rows = max((len(c) for c in columns), default=0)
    height = SKILLS_Y + rows * (BOX_H + ROW_GAP) + TOP
    at: dict[str, tuple[float, float]] = {}  # each box's top-left corner
    row_w = len(agents) * (BOX_W + COL_GAP) - COL_GAP
    for i, a in enumerate(agents):
        at[a["name"]] = ((width - row_w) / 2 + i * (BOX_W + COL_GAP), TOP)
    for c, column in enumerate(columns):
        for r, name in enumerate(column):
            at[name] = (COL_GAP + c * (BOX_W + COL_GAP), SKILLS_Y + r * (BOX_H + ROW_GAP))
    names = list(at)
    short = _short(names)
    kinds = {a["name"] for a in agents}
    edges = []
    for name in names:
        x, y = at[name]
        for other in uses.get(name, []):
            if other not in at:
                continue
            ox, oy = at[other]
            if name in kinds:  # an agent: from its bottom into the skill's left side
                sx, sy, ex, ey = x + BOX_W / 2, y + BOX_H, ox, oy + BOX_H / 2
                path = (
                    f"M{sx:.0f} {sy:.0f}C{sx:.0f} {sy + 50:.0f} "
                    f"{ex - 40:.0f} {ey:.0f} {ex:.0f} {ey:.0f}"
                )
            else:  # skill to skill, in one column: an arc on its right, wider when going up
                sx, sy, ey = x + BOX_W, y + BOX_H / 2, oy + BOX_H / 2
                bulge = 18 + abs(ey - sy) / 4 + (10 if ey < sy else 0)
                path = (
                    f"M{sx:.0f} {sy:.0f}C{sx + bulge:.0f} {sy:.0f} "
                    f"{sx + bulge:.0f} {ey:.0f} {sx:.0f} {ey:.0f}"
                )
            edges.append({"from": name, "to": other, "path": path})
    return {
        "width": width,
        "height": height,
        "box": {"w": BOX_W, "h": BOX_H},
        "boxes": [
            {
                "name": n,
                "label": short[n],
                "agent": n in kinds,
                "x": round(at[n][0]),
                "y": round(at[n][1]),
            }
            for n in names
        ],
        "edges": edges,
    }


def _view(entries: list[dict[str, Any]]) -> dict[str, Any]:
    agents = [e for e in entries if e["kind"] == "agent"]
    skills = [e for e in entries if e["kind"] == "skill"]
    groups, alone = _groups(skills)
    uses = {e["name"]: sorted(set(e["uses"]) & {x["name"] for x in entries}) for e in entries}
    named_by = {
        e["name"]: sorted(n for n, used in uses.items() if e["name"] in used) for e in entries
    }
    by_name = {e["name"]: e for e in entries}

    def card(name: str) -> dict[str, Any]:
        e = by_name[name]
        return {
            "name": name,
            "kind": e["kind"],
            "summary": e["summary"],
            "source": SOURCE + e["path"],
            "uses": uses[name],
            "named_by": named_by[name],
        }

    sections = []
    if agents:
        sections.append({"title": "Agents", "cards": [card(a["name"]) for a in agents]})
    for group in groups:
        sections.append({"title": f"Around {group[0]}", "cards": [card(n) for n in group]})
    if alone:
        sections.append({"title": "On their own", "cards": [card(n) for n in alone]})
    return {
        "counts": {"skills": len(skills), "agents": len(agents)},
        "agents": [a["name"] for a in agents],
        "drawing": _drawing(agents, [*groups, *([alone] if alone else [])], uses),
        "sections": sections,
    }


async def read() -> dict[str, Any]:
    """`skills`: the tab's view, or None with `error` saying why there is none; `read_at`:
    when the catalog was fetched."""
    if _cache is None:
        return await _read()
    if time.monotonic() >= _cache[0]:
        refresh.start("skills", _read)
    return _cache[1]


async def _read() -> dict[str, Any]:
    global _cache
    try:
        with upstream.timed("skills"):
            async with httpx.AsyncClient(
                verify=upstream.TLS, transport=transport, timeout=3.0
            ) as client:
                body = (await client.get(URL)).raise_for_status().json()
        answer: dict[str, Any] = {"skills": _view(_entries(body)), "error": None}
    except httpx.HTTPStatusError as exc:
        answer = {"skills": None, "error": f"GitHub answered {exc.response.status_code}"}
    except httpx.HTTPError as exc:
        answer = {
            "skills": None,
            "error": f"GitHub did not answer: {str(exc) or type(exc).__name__}",
        }
    except (KeyError, TypeError, ValueError) as exc:
        answer = {"skills": None, "error": f"not a skills catalog: {exc!r}"}
    answer["read_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    _cache = (time.monotonic() + (RETRY if answer["error"] else TTL), answer)
    return answer
