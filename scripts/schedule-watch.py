#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Which scheduled workflows went red or haven't run on time (PT-293).

    scripts/schedule-watch.py [--workflows .github/workflows] [--now ISO] [--grace-hours 12]

For each workflow with an `on.schedule`, reads its latest scheduled run through `gh api`.
It is off schedule when that run failed (failure, timed_out, startup_failure), or when no
scheduled run started within the cron's longest gap (at least a day) plus the grace since
the last one (or since GitHub registered the workflow). Skipped (dormant), cancelled and
running runs are fine. Prints one Slack message naming each, or nothing when all are fine;
schedule-watch.yml posts what it prints to #platform-alerts (RUNBOOK, Schedule watch).
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

RED = ("failure", "timed_out", "startup_failure")
BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
LA = ZoneInfo("America/Los_Angeles")


def _values(field: str, low: int, high: int) -> set[int]:
    out: set[int] = set()
    for part in field.split(","):
        span, _, step = part.partition("/")
        if span == "*":
            first, last = low, high
        elif "-" in span:
            first, last = (int(x) for x in span.split("-"))
        else:
            first = last = int(span)
            if step:  # "5/15": from 5 to the end
                last = high
        out.update(range(first, last + 1, int(step or 1)))
    return out


def _firings(cron: str, start: datetime, days: int) -> list[datetime]:
    fields = cron.split()
    minutes, hours, doms, months, dows = (
        _values(f, *b) for f, b in zip(fields, BOUNDS, strict=True)
    )
    dows = {d % 7 for d in dows}
    # As cron: with both day fields restricted, a day matching either fires.
    either = fields[2] != "*" and fields[4] != "*"
    out = []
    for n in range(days):
        day = start + timedelta(days=n)
        dom, dow = day.day in doms, day.isoweekday() % 7 in dows
        if day.month in months and ((dom or dow) if either else (dom and dow)):
            out += [day.replace(hour=h, minute=m) for h in sorted(hours) for m in sorted(minutes)]
    return out


def period(crons: list[str]) -> timedelta:
    """The longest gap between two firings of the crons (UTC), over a year and a bit."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    times = sorted({t for c in crons for t in _firings(c, start, 400)})
    return max(b - a for a, b in pairwise(times))


def _when(t: datetime) -> str:
    return t.astimezone(LA).strftime("%a %Y-%m-%d %H:%M %Z")


def _hours(span: timedelta) -> str:
    return f"{span.total_seconds() / 3600:g} hours"


def _parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def problem(
    crons: list[str],
    latest: dict[str, Any] | None,
    registered: datetime,
    now: datetime,
    grace: timedelta,
) -> str | None:
    """Why the workflow is off schedule, or None when it is fine."""
    every = period(crons)
    reasons = []
    if latest and latest.get("conclusion") in RED:
        started = _when(_parse(latest["created_at"]))
        reasons.append(
            f"latest scheduled run ({started}) ended {latest['conclusion']}: {latest['html_url']}"
        )
    # GitHub runs a sub-daily cron here only every 8 to 24 hours (RUNBOOK, PT-96): give it a day.
    due = max(every, timedelta(days=1)) + grace
    since = _parse(latest["created_at"]) if latest else registered
    if now - since > due:
        what = "" if latest else ", when GitHub registered it"
        reasons.append(
            f"no scheduled run since {_when(since)}{what}, over {_hours(due)} ago"
            f" (cron {', '.join(crons)})"
        )
    return "; ".join(reasons) or None


def _gh(path: str) -> Any:
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    root = Path(__file__).resolve().parent.parent
    parser.add_argument("--workflows", type=Path, default=root / ".github/workflows")
    parser.add_argument("--now", type=_parse, default=datetime.now(UTC))
    parser.add_argument("--grace-hours", type=float, default=12)
    args = parser.parse_args()

    lines = []
    for file in sorted([*args.workflows.glob("*.yml"), *args.workflows.glob("*.yaml")]):
        doc = yaml.safe_load(file.read_text()) or {}
        on = doc.get("on", doc.get(True))  # PyYAML reads the key `on` as True
        schedule = on.get("schedule") if isinstance(on, dict) else None
        if not schedule:
            continue
        api = f"repos/{{owner}}/{{repo}}/actions/workflows/{file.name}"
        workflow = _gh(api)
        runs = _gh(f"{api}/runs?event=schedule&per_page=1")["workflow_runs"]
        why = problem(
            [s["cron"] for s in schedule],
            runs[0] if runs else None,
            _parse(workflow["created_at"]),
            args.now,
            timedelta(hours=args.grace_hours),
        )
        if why:
            lines.append(f"• {workflow['name']} ({file.name}): {why}")
    if lines:
        print(":warning: Scheduled workflows off schedule (schedule-watch.yml, RUNBOOK):")
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
