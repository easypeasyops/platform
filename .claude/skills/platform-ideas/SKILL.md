---
name: platform-ideas
scope: generic
stage: plan
description: Come up with new, high-value best-practice ideas that make the platform more reliable, scalable and maintainable and, once the owner picks them, file them in Jira as epics and tickets. Use when they ask for "new ideas", "what should we build next", "what's missing", "how do we raise the radar", or "add epics and tickets for ...".
---

# Platform ideas

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<key>` is `atlassian.project` (lowercase in branch and ref names), `<context>` is `cluster.context`.

This repo's part of the skill, which wins where it says more:

!`cat "$(git rev-parse --show-toplevel)/.claude/project/ideas.md"`

Find the few changes that would most improve the platform's **reliability, scalability and
maintainability**: established best practices the owner wouldn't have listed themselves,
grounded in what the repo shows today and new to the board. `/platform-ticket`'s Jira rules
apply.

- **Reliable:** it fails less, fails safely, and recovers by itself or by a tested step
  (SLOs and error budgets, failover and restore drills, safe rollouts, admission policy).
- **Scalable:** more apps, load, environments or clusters without more hand work or a
  redesign (resource budgets, autoscaling, self-service onboarding, multi-cluster).
- **Maintainable:** easy to change, test, upgrade and hand over (tests and gates in CI,
  pinned and automated upgrades, one source of truth, docs that can't drift).

The best idea is usually the root cause behind pain the platform already had, not the
practice that is merely absent. Evidence of pain (an incident, a revert, the same fix
twice) outranks evidence of absence.

## 1. Gather the evidence (read only)

- **Board** (`<key>`): epics (`issuetype = Epic`); open work (`statusCategory != Done`: summary,
  status, parent); recent work (`resolved >= -30d`: summary, labels); incidents
  (`labels = incident AND created >= -90d`) and what each one's fix left undone.
- **Repeated fixes:** `git log --since=30.days --name-only --format='%s' origin/main`, grouped
  by the area the fixes touch. Three fixes in one area point at a missing root cause.
- **Reverts and hot fixes:** `git log --since=30.days --oneline --grep='^Revert' origin/main`,
  and PRs merged within an hour of the one they fix: the change-failure signal.
- **CI:** `gh run list --repo <platform> --limit 100 --json workflowName,conclusion,createdAt,updatedAt`:
  per workflow, the failure rate and the median and slowest durations. A job that fails
  then passes on rerun at the same commit is flaky.
- **Repo:** the docs this repo's part names: TODO, "later", "not yet", "by hand".
- What else this repo's part lists.

Note each finding with where it came from (ticket key, `path:line`, commit, run link): an
idea is only as good as the line it quotes.

## 2. Generate

Draft about 12, keep the best 5 to 8. Each must be:

- **New:** not an existing ticket, open or Done (search all summaries for its key words,
  and check `origin/main` for what it would add: an idea can repeat work shipped days before
  when only open tickets are searched). A tracked gap can outlive the work that
  closed it; check it against shipped tickets before quoting it. One that
  nearly covers it gets a comment instead.
- **A best practice:** a named, established practice (from SRE, Kubernetes, CNCF, DORA or
  the tool's own docs) that serves one of the three, not a one-off fix. Name the practice
  and the pillar.
- **Evidenced:** quotes a finding from step 1 with its source. No source, no idea.
- **Provable:** says what will show it worked (a metric moving, a drill passing, a CI gate
  failing on a bad input). That becomes its "Done when".
- **Sized:** one PR or a short stack; bigger is an epic with stories. A change to what
  consumers of the platform depend on is breaking: size it as expand, migrate, contract.

Drop, or rework, an idea that:

- brings in a new tool where one already installed can do it with configuration;
- adds a standing hand step, or a second source of truth for something git already holds;
- costs more to keep running than the failure or toil it removes.

Removing something (an unused component, a duplicated path, a manual step) counts as an
idea for maintainability; look for one.

**Rank** each kept idea on impact (1 to 3: how much failure or toil it removes on its
pillar, weighted as this repo's part says) and confidence (1 to 3: pain seen, a tracked
gap, a practice merely missing). Order by impact × confidence, then by smaller size. Mix
them: at least one per pillar, then as this repo's part says. Note which ideas depend on
another (SLOs before burn-rate alerts) and order those so each one lands on the one before.

## 3. Show them

Lead with the one you'd do first and why, then:

| # | Idea | Pillar: practice | Evidence (source) | Proven by | Size | Epic |
|---|---|---|---|---|---|---|

Size: S (under a day, one PR), M (a short stack), L (a new epic). Epic: an existing one, or
"new epic: <name>" when none fits. Below the table, name the dependencies between ideas,
and the ideas that overlap a ticket and what you'd add there.

Stop. End with `wrap_up`: "File them all" first, "Let me pick" second.

## 4. File the picked ones

In the [house format](../platform-ticket/house-format.md): a new epic first if needed, then
each story with `parent` set, `## Problem` quoting the evidence and its source, and the
"Proven by" as its `## Done when`. Link ideas that depend on another with `Blocks`, as
`/platform-ticket` does. Backlog, unless the owner says sprint. Report key, link, summary
and epic for each, and what you didn't file and why.
