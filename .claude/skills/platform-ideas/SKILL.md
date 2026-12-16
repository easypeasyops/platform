---
name: platform-ideas
scope: generic
stage: plan
description: Come up with new, high-value ideas for the platform and, once the owner picks them, file them in Jira as PT epics and tickets. Use when they ask for "new ideas", "what should we build next", "what's missing", "how do we raise the radar", or "add epics and tickets for ...".
---

# Platform ideas

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<key>` is `atlassian.project` (lowercase in branch and ref names), `<context>` is `cluster.context`.

This repo's part of the skill, which wins where it says more:

!`cat "$(git rev-parse --show-toplevel)/.claude/project/ideas.md"`

Find the few changes that would help the platform most, ideas the owner wouldn't have listed
themselves: grounded in what the repo shows today, new to the board, each teaching
a best practice. `/platform-ticket`'s Jira rules apply.

## 1. Gather the evidence (read only)

- **Board** (`<key>`): epics (`issuetype = Epic`); open work (`statusCategory != Done`: summary,
  status, parent); recent work (`resolved >= -14d`: summary, labels). Repeated fixes in
  one area point at a missing root cause.
- **Repo:** `git log --since=14.days --oneline origin/main`, and the docs this repo's part
  names: TODO, "later", "not yet", "by hand".
- **CI:** `gh run list --repo <platform> --limit 30`: slow or flaky jobs.
- What else this repo's part lists.

## 2. Generate

Draft about 12, keep the best 5 to 8. Each must be:

- **New:** not an existing ticket, open or Done (search all summaries for its key words,
  and check `origin/main` for what it would add: PT-296 repeated PT-190, shipped six days
  before, because only open tickets were searched). A tracked gap can outlive the work that
  closed it; check it against shipped tickets before quoting it. One that
  nearly covers it gets a comment instead.
- **Evidenced:** a gap this repo tracks, a repeated fix, a slow job, a hand step, or an industry
  practice the platform lacks; quote it and say where.
- **On goal:** this repo's part says what the goal is.
- **Sized:** one PR or a short stack; bigger is an epic with stories.

Mix them as this repo's part says; otherwise one that fills the biggest gap, one that
removes a hand step, one that teaches a new practice.

## 3. Show them

Lead with the one you'd do first and why, then:

| # | Idea | Why it helps (evidence) | Gap it fills | Size | Epic |
|---|---|---|---|---|---|

Size: S (under a day, one PR), M (a short stack), L (a new epic). Epic: an existing one, or
"new epic: <name>" when none fits. Below, name ideas that overlap a ticket and what you'd
add there.

Stop. End with `wrap_up`: "File them all" first, "Let me pick" second.

## 4. File the picked ones

In the [house format](../platform-ticket/house-format.md): a new epic first if needed, then
each story with `parent` set and `## Problem` quoting the evidence. Backlog, unless the owner
says sprint. Report key, link, summary and epic for each, and what you didn't file and why.
