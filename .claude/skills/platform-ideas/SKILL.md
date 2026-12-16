---
name: platform-ideas
stage: plan
description: Come up with new, high-value ideas for the platform and, once the owner picks them, file them in Jira as PT epics and tickets. Use when they ask for "new ideas", "what should we build next", "what's missing", "how do we raise the radar", or "add epics and tickets for ...".
---

# Platform ideas

The owner and the Atlassian values, from `platform.yaml` as this skill loads (PT-277):

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>` (PT-279), `<key>` is `atlassian.project` (lowercase in branch and ref names), `<context>` is `cluster.context`.

Find the few changes that would help the platform most, ideas the owner wouldn't have listed
himself: grounded in what the repo and cluster show today, new to the board, each teaching
a best practice. `/platform-ticket`'s Jira rules apply.

## 1. Gather the evidence (read only)

- **Radar:** the latest six rows of `docs/radar/scores.json` (`score`, `gaps`, `next`) and
  the rubric in its `meta`. The goal is 5 on every axis under the stricter rubric of
  2026-12-15 (a 5 is proven on a scheduled cloud run); the lowest axis counts most.
- **Board** (`<key>`): epics (`issuetype = Epic`); open work (`statusCategory != Done`: summary,
  status, parent); recent work (`resolved >= -14d`: summary, labels). Repeated fixes in
  one area point at a missing root cause.
- **Repo:** `docs/DESIGN.md` and `docs/RUNBOOK.md`: TODO, "later", "not yet", "by hand".
  `git log --since=14.days --oneline origin/main`.
- **CI:** `gh run list --repo <platform> --limit 30`: slow or flaky jobs.
- **Cluster** (if up): `kubectl --context <context> get pods -A`: restarts, pending
  pods, memory pressure.

## 2. Generate

Draft about 12, keep the best 5 to 8. Each must be:

- **New:** not an existing ticket, open or Done (search all summaries for its key words,
  and check `origin/main` for what it would add: PT-296 repeated PT-190, shipped six days
  before, because only open tickets were searched). A radar gap can outlive the work that
  closed it; check it against shipped tickets before quoting it. One that
  nearly covers it gets a comment instead.
- **Evidenced:** a radar gap, a repeated fix, a slow job, a hand step, or an industry
  practice the platform lacks; quote it and say where.
- **On goal:** a fast loop on a laptop cluster. Laptop-sleep and production-grade HA rank
  low unless the evidence is strong.
- **Sized:** one PR or a short stack; bigger is an epic with stories.

Mix them: one that raises the lowest radar axis, one that removes a hand step, one that
teaches a new practice (SLO alerting, policy tests, chaos drills, SBOM diffing, preview
environments, cost or resource budgets).

## 3. Show them

Lead with the one you'd do first and why, then:

| # | Idea | Why it helps (evidence) | Radar axis | Size | Epic |
|---|---|---|---|---|---|

Size: S (under a day, one PR), M (a short stack), L (a new epic). Epic: an existing one, or
"new epic: <name>" when none fits. Below, name ideas that overlap a ticket and what you'd
add there.

Stop. End with `wrap_up`: "File them all" first, "Let me pick" second.

## 4. File the picked ones

In the [house format](../platform-ticket/house-format.md): a new epic first if needed, then
each story with `parent` set and `## Problem` quoting the evidence. Backlog, unless the owner
says sprint. Report key, link, summary and epic for each, and what you didn't file and why.
