---
name: platform-board
scope: generic
stage: plan
description: Brief the owner on the Jira board or plan it. By default a read-only brief of the active sprint that checks each open ticket against its PR and "Done when" and recommends the next ticket; asked to plan, it also sets each open ticket's priority and puts what can start now in the sprint. Use when they say "what is next", "anything left", "go over in progress tasks", "what is the state of KEY-<n>", "why is KEY-<n> still open", "plan the board", "prioritise the Jira board", "groom the board" or "what goes in the next sprint", "who is working on what" or "which session is on which ticket". Not for filing, starting or closing one ticket (/platform-ticket). KEY is the project's Jira key (atlassian.project in platform.yaml).
---

# The board

The Atlassian values and the owner, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<key>` is `atlassian.project` (lowercase in branch and ref names), `<context>` is `cluster.context`.

This repo's part of the skill, which wins where it says more:

!`cat "$(git rev-parse --show-toplevel)/.claude/project/board.md"`

Project `atlassian.project` on `atlassian.site` (cloudId `atlassian.cloudId`), through
the Atlassian connector; without it, say so and stop. The board shows only tickets
in a started sprint: a status alone doesn't put one there.

- **Brief** (the default): read only, but for moving In Progress tickets into the sprint
  (section 1). No transitions, comments, other sprint moves or new tickets; offer them at the end.
- **Plan** ("plan the board", "prioritise", "groom"): also changes priorities and what is
  in the sprint. Starting, closing or renaming a sprint, and any new ticket, are the owner's
  call: propose them.

## 1. The tickets

- Brief: `project = <key> AND sprint in openSprints() AND statusCategory != Done ORDER BY status, priority DESC`
  (no started sprint: `futureSprints()`, and say so). A question about one ticket briefs
  only that one, in full. Then the backlog's To Do, the candidates for next:
  `project = <key> AND (sprint is EMPTY OR sprint not in openSprints()) AND statusCategory = "To Do" AND issuetype != Epic ORDER BY priority DESC`.
  For these, check only Blocked, Session and Claim below: they have no PR or Done when
  to check yet.
- Plan: `project = <key> AND statusCategory != Done ORDER BY priority DESC`.
- Both: `project = <key> AND statusCategory = "In Progress" AND (sprint is EMPTY OR sprint not in openSprints())`.
  Anything In Progress belongs in the sprint (the owner, 2026-12-09): move each one in
  (`transitionJiraIssue` with `sprint`), even in a Brief, and name them in the report.
  The transition's result doesn't show the sprint: read each back with
  `key = <key>-<n> AND sprint in openSprints()` (one row, or move it again).

Ask only for summary, status, priority, labels and assignee: the whole sprint doesn't fit
one result.

## 2. Each ticket's evidence

- **Comments:** `listJiraIssueComments` (reading the issue gives only their count).
- **PR:** `gh pr list --repo <platform> --state all --search "<key>-<n>"`, and the
  app repo the ticket names. Open, merged or closed; CI green?
- **Done when:** once the PR merged, does each item hold? Read only: files on
  `origin/main`, CI run times, and what this repo's part adds.
- **Waits on:** merged but a Done when item still open: name the event its proof needs,
  and which kind it is:
  - **By hand now:** a dispatched run, a drill, a pause or a check run by hand. Offer it,
    with its cost or what it breaks.
  - **Scheduled:** a weekly run or drill, or "a day of …". Give the date.
  - **Not built yet:** proof that needs a fault or a tool nobody has made. Name that
    ticket, or offer to file one.
  - **May never happen:** a red that needs a real failure. Offer
    to reword the item to a test that shows it; rewording is the owner's call.
- **Blocked:** a "Waits on" that hasn't happened, the `parked` label, an open "Left for
  the owner" comment, or an open ticket it "is blocked by" (the issue's links:
  `getJiraIssue` with `view: evidence`).
- **Claim:** `gh api repos/<platform>/git/matching-refs/heads/claim/ --jq '.[] | .ref + " " + .object.sha'`
  lists the `claim/<key>-<n>` refs `/platform-ticket-work` holds; the holder is in the
  `session:` line of `gh api repos/<platform>/git/commits/<sha> --jq .message`
  (a claim whose message doesn't start `claim <key>-` predates that: holder unknown).
- **Session:** the sessions running on this machine, terminal and desktop: `ListAgents`
  (by name and `[ref]`), and `list_sessions` (desktop only, with state, branch and PR).
  A session is on a ticket when its claim names it or its title or branch has `<key>-<n>`:
  link it and say its state. Without those tools, use what sessions leave in git: the
  claims and `<key>-<n>` worktrees (`git worktree list`); say that live sessions weren't
  checked. Flag a stale claim: its ticket is Done, its PR merged, or its session isn't
  running and it has no open PR. Deleting it is the owner's call.

Flag a status the evidence contradicts: PR merged and Done when holds but still In
Progress, or In Progress with no PR and no comment in 3 days (stalled: say what it waits
on, or that nothing shows).


## 3. Plan only: priority and sprint

Priority comes from what is true today, not from age:

- **Highest / High:** a risk to prod or security now, something an app or another ticket
  is blocked on, or work in progress.
- **Medium:** wanted next, nothing blocks it.
- **Low:** parked, or waiting on a decision or an event.

Put what can start now in the sprint, highest first, no more than it can finish: about
what closed in the last 14 days (`project = <key> AND issuetype != Epic AND resolved >= -14d`,
`searchResultMode: count`), less what is already In Progress. Say the number you used.
Parked and waiting tickets stay in the backlog. Read each move back as in section 1, and
each priority change in the report's was/now column.

## 4. Report

Lead with the answer:

1. **Next:** one ticket and why. Finishing comes before starting: a ticket that can close
   now (merged, Done when holds) or one that unblocks others goes first; else the highest
   priority that can start now (not parked, waiting or held by another session), from the
   sprint or the backlog. Ties: what this repo's part says. A backlog one
   needs a sprint move first (Brief offers it, Plan makes it). Two that touch different
   files can run side by side: say so.
2. **Table:** ticket, status, sprint or backlog (Plan: priority was and now), the evidence
   (PR, merged, Done when met, partly or not), the next step and who takes it. Link
   everything the table names: the ticket (`[<key>-<n>](https://<atlassian.site>/browse/<key>-<n>)`),
   each PR, CI or GKE run and GitHub issue by its full URL, and a session as
   `[its title](#local_<id>)`. Never a bare `#123` or run ID. When most of the In
   Progress tickets are merged and waiting, group the rows by their Waits on kind
   (being built, by hand now, scheduled, not built yet, may never happen), so the ones
   that can close tonight stand out.
3. **Who's on what:** each session or claim on a ticket: the ticket, the session
   (linked) and its state, terminal or desktop, since when, and whether the claim is stale.
   Asked only "who is working on what", give just this.
4. **Waiting on the owner:** what only they can do (merge a prod PR, push a tag, sign in,
   decide), each with the exact command or click.

Fewer than 10 open tickets (`project = <key> AND statusCategory != Done AND issuetype != Epic`,
sprint and backlog) means the board is running low: run `/platform-ideas` without being
asked. Filing what it proposes still waits for the owner's pick.

Quote what you saw and name what you couldn't check. End with `wrap_up`: the recommended
ticket first ("Start <key>-<n>"), then closing one that is ready.
