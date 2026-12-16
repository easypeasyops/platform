#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""What in expiries.yaml is due: past its date, within --days of it, or `unknown` (PT-292).

    scripts/expiries.py [--file expiries.yaml] [--days 30] [--today YYYY-MM-DD]

Prints one Slack message naming each due entry and how to renew it, or nothing when
nothing is due; expiries.yml posts what it prints to #platform-alerts. Exits 1, printing
nothing to stdout, when an entry is malformed: no date (or `unknown`), a field missing, or
a value that looks like a token (RUNBOOK, Expiries).
"""

import argparse
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

FIELDS = ("name", "expires", "what", "where", "used_by", "renew")
# GitHub, Slack, Atlassian and AWS key prefixes, a PEM block, or any long unbroken run of
# token characters: a secret's value, never a name.
TOKEN = re.compile(
    r"gh[pousr]_|github_pat_|xox[abposr]-|ATATT|AKIA[0-9A-Z]{12}|-----BEGIN|[A-Za-z0-9+=]{40,}"
)


def problems(entries: Any) -> list[str]:
    """Why the list is malformed, one line each; empty when it is fine."""
    if not isinstance(entries, list) or not entries:
        return ["expiries: a non-empty list is required"]
    found = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            found.append(f"entry {i}: not a mapping")
            continue
        name = entry.get("name", f"entry {i}")
        for field in FIELDS:
            if entry.get(field) in (None, ""):
                found.append(f"{name}: no {field}")
        expires = entry.get("expires")
        is_day = isinstance(expires, date) and not isinstance(expires, datetime)
        if expires is not None and not is_day and expires != "unknown":
            found.append(f"{name}: expires is {expires!r}, not a YYYY-MM-DD date or unknown")
        for field, value in entry.items():
            if TOKEN.search(str(value)):
                found.append(f"{name}: {field} looks like it holds a token")
    return found


def due(entries: list[dict[str, Any]], today: date, days: int) -> list[str]:
    """One line per entry past its date, within `days` of it, or unknown."""
    lines = []
    for e in entries:
        if e["expires"] == "unknown":
            when = "expiry date unknown: find it and record it"
        else:
            left = (e["expires"] - today).days
            if left > days:
                continue
            when = f"expires {e['expires']}, in {left} days"
            if left < 0:
                when = f"expired {e['expires']}"
        lines.append(
            f"• {e['name']} ({e['what']}): {when}. Used by {e['used_by']}. Renew: {e['renew']}"
        )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    root = Path(__file__).resolve().parent.parent
    parser.add_argument("--file", type=Path, default=root / "expiries.yaml")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()

    entries: Any = (yaml.safe_load(args.file.read_text()) or {}).get("expiries")
    if found := problems(entries):
        print("\n".join(f"{args.file.name}: {p}" for p in found), file=sys.stderr)
        return 1
    if lines := due(entries, args.today, args.days):
        print(f"Due within {args.days} days, or of unknown date ({args.file.name}, RUNBOOK):")
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
