---
name: platform-ideas
description: Come up with new, high-value ideas for the platform and, once Emrah picks them, file them in Jira as PT epics and tickets. Use when he asks for "new ideas", "what should we build next", "what's missing", "how do we raise the radar", or "add epics and tickets for ...".
---

# Platform ideas

Find the few changes that would help the platform most, show them to Emrah, and file the
ones he picks as PT tickets under the right epic. The aim is ideas he wouldn't have listed
himself: grounded in what the repo and cluster show today, new to the board, and each one
teaching a best practice worth learning.

Read `CLAUDE.md` and `.claude/agents/platform/platform-devops-engineer.md` first. Their
Jira rules apply: a new ticket or epic needs Emrah's yes, and you check for an existing one
before filing.

## 1. Gather the evidence

Everything here is read-only.

- **Radar:** the latest six rows in `docs/radar/scores.json` (`score`, `gaps`, `next`), and
  the rubric in its `meta`. An axis below 4 is where an idea counts most. The sprint goal
  is a minimum of 4 on every axis.
- **Board:** use the PT project on consultingcem.atlassian.net.
  - Epics: `project = PT AND issuetype = Epic`.
  - Open work: `project = PT AND statusCategory != Done`. Ask for summary, status and
    parent only.
  - Recent work: `project = PT AND resolved >= -14d`. Ask for summary and labels. Repeated
    fixes in one area point at the root cause that is still missing.
- **Repo:** read `docs/DESIGN.md` and `docs/RUNBOOK.md`. Look for anything marked TODO,
  "later", "not yet" or "by hand".
- **Recent history:** `git log --since=14.days --oneline origin/main`.
- **CI:** `gh run list --repo easypeasyops/platform --limit 30`. Look for slow or flaky jobs.
- **Cluster (optional):** if `kind-shortly` is up, check
  `kubectl --context kind-shortly get pods -A`. Look for restarts, pending pods and memory
  pressure.

## 2. Generate ideas

Draft about 12 ideas, then keep the best 5 to 8. Each idea must:

- **Be new:** not already a ticket or a duplicate of one. Search the open tickets'
  summaries for its key words. If a ticket nearly covers it, say so and suggest a comment
  on that ticket instead.
- **Rest on evidence:** a radar gap, a repeated fix, a slow job, a hand step in the
  RUNBOOK, or a known industry practice the platform lacks. Quote the evidence and name
  where you saw it.
- **Fit Emrah's goal:** learning best practices on a laptop cluster, with a fast loop.
  Ideas about the laptop sleeping or production-grade high availability rank low. Don't
  propose them unless the evidence is strong.
- **Fit one PR, or a short stack:** if it's bigger, it's an epic with stories.

Mix the kinds of ideas: at least one that raises the lowest radar axis, one that removes a
hand step, and one that teaches a practice the platform doesn't use yet. Examples of that
last kind: SLO-based alerting, policy tests, chaos drills, SBOM diffing, preview
environments, and cost or resource budgets.

## 3. Show them to Emrah

Lead with the single idea you'd do first and one line on why. Then show a table with
these columns:

| # | Idea | Why it helps (evidence) | Radar axis | Size | Epic |
|---|---|---|---|---|---|

- **Size** is S, M or L: S is under a day in one PR, M is a short stack, and L becomes a
  new epic.
- **Epic** is an existing epic (PT-41, PT-42, PT-43, PT-51, PT-65, PT-66 or PT-67; check
  the list, since it changes), or "new epic: <name>" only when none fits.

Below the table, name any idea that overlaps an existing ticket, and what you'd add to
that ticket instead.

Stop here. End with `wrap_up`, asking which ideas to file. Make "File them all" the first
button, and "Let me pick" the second.

## 4. File the ones he picks

For each picked idea:

1. **Epic:** if it needs a new one, create it first. Use issue type Epic, and name it the
   way the existing ones are named, as an outcome: "<Area>: <what is true when it's done>".
2. **Story:** create it in PT with a `parent` set to the epic. Use the house format for
   the summary and description:
   - **Summary:** what is true when it's done, in a plain sentence of 60 to 110
     characters. Don't start it with "Add" or "Implement".
   - **Description:** three sections.
     - `## Problem`: what's wrong or missing today, with the evidence you quoted.
     - `## Design`: the proposed approach in a few bullets, and "Not in scope" where it
       helps.
     - `## Done when`: bullets, each one checkable. Examples: a test passes, a CI time,
       a cluster metric, or a RUNBOOK section exists.
   - **Labels:** `platform` plus one or two topic labels already used on the board, such
     as `observability`, `reliability`, `delivery-safety` or `alerting`.
   - **Priority:** Medium, unless the evidence shows a risk that exists now.
3. **Backlog:** leave it in the backlog. Put it in the sprint only if Emrah says so.

Then report a short list (key, link, summary, epic) and anything you didn't file and why.
Say times in America/Los_Angeles.
