"""The Skills tab: the platform's Claude skills and agents, read from .claude/catalog.json on
`main` (scripts/gen_skill_catalog.py writes it, and CI fails on a stale one), so a skill
merged there shows here within a day, without a release.

The tab is a board: a lane per stage of platform work (an entry's `stage`, from its
SKILL.md), a card per skill saying what it does, the phrases that start it (`triggers`) and
the skills it hands off to (`uses`); the agents in a strip above. Nothing here is hand-kept:
a new skill lands in its lane, or in "Other" without a stage this tab knows.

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
# The lanes, in the order of platform work: (stage, title, what it is for).
LANES = (
    ("plan", "Plan", "what to work on next"),
    ("build", "Build", "make the change, get it green"),
    ("ship", "Ship", "release and promote"),
    ("run", "Run & fix", "operate the apps, diagnose, roll back"),
    ("document", "Document", "write it down"),
)
SHOWN = 3  # triggers on a card before "more"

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


def _short(names: list[str]) -> dict[str, str]:
    """Each name without the prefix every name shares (platform-), for the chips."""
    first, last = min(names), max(names)  # the shared prefix of these two is everyone's
    pairs = enumerate(zip(first, last, strict=False))
    shared = next((i for i, (a, b) in pairs if a != b), len(first))
    prefix = first[: first.rfind("-", 0, shared) + 1] if len(names) > 1 else ""
    return {n: n[len(prefix) :] or n for n in names}


def _view(entries: list[dict[str, Any]]) -> dict[str, Any]:
    names = [e["name"] for e in entries]
    short = _short(names)

    def card(e: dict[str, Any]) -> dict[str, Any]:
        uses = sorted(set(e["uses"]) & set(names))
        triggers = [t for t in e.get("triggers") or [] if isinstance(t, str)]
        return {
            "name": e["name"],
            "label": short[e["name"]],
            "kind": e["kind"],
            "summary": e["summary"],
            "source": SOURCE + e["path"],
            "triggers": triggers[:SHOWN],
            "more": triggers[SHOWN:],
            "then": [{"name": n, "label": short[n]} for n in uses],
        }

    skills = sorted((e for e in entries if e["kind"] == "skill"), key=lambda e: e["name"])
    known = {key for key, _, _ in LANES}
    lanes = [
        {"key": key, "title": title, "hint": hint, "cards": cards}
        for key, title, hint in LANES
        if (cards := [card(e) for e in skills if e.get("stage") == key])
    ]
    other = [card(e) for e in skills if e.get("stage") not in known]
    if other:
        lanes.append({"key": "other", "title": "Other", "hint": "no stage", "cards": other})
    return {
        "counts": {"skills": len(skills), "agents": len(entries) - len(skills)},
        "agents": [card(e) for e in entries if e["kind"] == "agent"],
        "lanes": lanes,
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
