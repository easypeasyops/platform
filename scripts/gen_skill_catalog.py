#!/usr/bin/env python3
"""Generate .claude/catalog.json: the platform's Claude skills and agents, for servicemonitor.

Run from the repository root:

    scripts/gen_skill_catalog.py            # write .claude/catalog.json
    scripts/gen_skill_catalog.py --check    # exit 1 if it is stale

One entry per skill (.claude/skills/<name>/SKILL.md) and agent (.claude/agents/**/*.md):
its name, kind, path, a summary (its description up to the phrases that say when to use
it), `triggers` (the quoted phrases after that), `stage` (its frontmatter's `stage:`, one of
STAGES, or null) and `uses`: the other skills and agents its text names. servicemonitor's Skills tab
reads this file from `main` once a day (tools/servicemonitor/app/skills.py), so a change
under .claude/skills or .claude/agents regenerates it in the same PR
(tests/test_skill_catalog.py fails on a stale one).
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

OUT = Path(".claude/catalog.json")
# Where a description stops saying what the skill does and starts saying when to use it.
TRIGGER = re.compile(r"\s+(?:Use (?:when|for|this|it)|Trigger with)\b")
KEY = re.compile(r"^([\w-]+):\s*(.*)$")
# Where a skill sits in platform work, in this order on servicemonitor's Skills tab.
STAGES = ("plan", "build", "ship", "run", "document")
# Whether it would work in another repo with its own platform.yaml (generic) or only knows
# this platform (platform): what a shared plugin can take.
SCOPES = ("generic", "platform")
PROJECT_PART = re.compile(r"\.claude/project/[\w-]+\.md")


def _split(text: str, path: Path) -> tuple[dict[str, str], str]:
    """A file's frontmatter and body. The frontmatter is read as Claude Code reads it, key by
    key, not as YAML: a description may hold ": " unquoted, which YAML refuses."""
    if not text.startswith("---\n"):
        raise ValueError(f"{path}: no frontmatter")
    head, _, body = text[4:].partition("\n---\n")
    front: dict[str, str] = {}
    key: str | None = None
    for line in head.splitlines():
        match = KEY.match(line)
        if match:
            key = match[1]
            front[key] = match[2]
        elif key:  # an indented line carries on the key before it
            front[key] += " " + line.strip()
    for name, raw in front.items():
        value = re.sub(r"^[>|][+-]?\s", "", raw.strip() + " ").strip()  # a block scalar
        front[name] = value[1:-1] if value[:1] == value[-1:] and value[:1] in "\"'" else value
    if not front.get("name") or not front.get("description"):
        raise ValueError(f"{path}: frontmatter needs a name and a description")
    return front, body


def summary(description: str) -> str:
    """The description up to its first "Use when ..." (or "Use for", "Trigger with")."""
    flat = " ".join(description.split())
    match = TRIGGER.search(flat)
    return (flat[: match.start()] if match else flat).strip()


def triggers(description: str) -> list[str]:
    """The quoted phrases after the description's "Use when": what starts the skill."""
    flat = " ".join(description.split())
    match = TRIGGER.search(flat)
    return re.findall(r'"([^"]+)"', flat[match.start() :]) if match else []


def catalog(root: Path) -> list[dict[str, Any]]:
    files = [("skill", p) for p in sorted((root / ".claude/skills").glob("*/SKILL.md"))]
    files += [("agent", p) for p in sorted((root / ".claude/agents").rglob("*.md"))]
    found = []
    for kind, path in files:
        front, body = _split(path.read_text(), path)
        stage = front.get("stage") or None
        if stage not in (None, *STAGES):
            raise ValueError(f"{path}: stage {stage!r} is not one of {', '.join(STAGES)}")
        scope = front.get("scope") or None
        if scope not in (None, *SCOPES):
            raise ValueError(f"{path}: scope {scope!r} is not one of {', '.join(SCOPES)}")
        # A skill's repo-specific part (.claude/project/<file>.md, which it loads) counts as
        # its body: what that part names, the skill uses.
        for part in sorted(set(PROJECT_PART.findall(body))):
            if (root / part).is_file():
                body += "\n" + (root / part).read_text()
        found.append((kind, path, front["name"], front["description"], stage, scope, body))
    names = {entry[2] for entry in found}
    entries = []
    for kind, path, name, description, stage, scope, body in found:
        # A name counts only whole (not as the start of a longer word like platform-gh-x).
        uses = sorted(
            other
            for other in names - {name}
            if re.search(rf"(?<![\w-]){re.escape(other)}(?![\w-])", body)
        )
        entries.append(
            {
                "name": name,
                "kind": kind,
                "path": path.relative_to(root).as_posix(),
                "summary": summary(description),
                "triggers": triggers(description),
                "stage": stage,
                "scope": scope,
                "uses": uses,
            }
        )
    return sorted(entries, key=lambda e: (e["kind"] != "agent", e["name"]))


def render(root: Path) -> str:
    return json.dumps({"entries": catalog(root)}, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the output is stale")
    args = parser.parse_args()
    text = render(Path.cwd())
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            print(f"{OUT} is stale: run scripts/gen_skill_catalog.py", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
