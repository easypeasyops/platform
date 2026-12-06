---
name: platform-board
description: Brief Emrah on the PT board or plan it. By default a read-only brief of the active sprint that checks each open ticket against its PR and "Done when" and recommends the next ticket; asked to plan, it also sets each open ticket's priority and puts what can start now in the sprint. Use when he says "what is next", "anything left", "go over in progress tasks", "what is the state of PT-<n>", "why is PT-<n> still open", "plan the board", "prioritise the PT board", "groom the board" or "what goes in the next sprint". Not for filing, starting or closing one ticket (/platform-ticket).
---

# The PT board

Project `PT` on consultingcem.atlassian.net (cloudId `f13d0ce1-a12f-45b4-823d-4a4524dc8f6f`),
through the Atlassian connector; without it, say so and stop. The board shows only tickets
in a started sprint: a status alone doesn't put one there.

- **Brief** (the default): read only. No transitions, comments, sprint moves or new
  tickets; offer them at the end.
- **Plan** ("plan the board", "prioritise", "groom"): also changes priorities and what is
  in the sprint. Starting, closing or renaming a sprint, and any new ticket, are Emrah's
  call: propose them.

## 1. The tickets

- Brief: `project = PT AND sprint in openSprints() AND statusCategory != Done ORDER BY status, priority DESC`
  (no started sprint: `futureSprints()`, and say so). A question about one ticket briefs
  only that one, in full. Then the backlog's To Do, the candidates for next:
  `project = PT AND (sprint is EMPTY OR sprint not in openSprints()) AND statusCategory = "To Do" AND issuetype != Epic ORDER BY priority DESC`.
  For these, check only Blocked, Session and Claim below: they have no PR or Done when
  to check yet.
- Plan: `project = PT AND statusCategory != Done ORDER BY priority DESC`.

Ask only for summary, status, priority, labels and assignee: the whole sprint doesn't fit
one result.

## 2. Each ticket's evidence

- **Comments:** `listJiraIssueComments` (reading the issue gives only their count).
- **PR:** `gh pr list --repo easypeasyops/platform --state all --search "PT-<n>"`, and the
  app repo the ticket names. Open, merged or closed; CI green?
- **Done when:** once the PR merged, does each item hold? Read only: files on
  `origin/main`, CI run times, `kubectl --context kind-shortly get ...`, Argo CD sync.
- **Blocked:** a "Waits on" that hasn't happened, the `parked` label, an open "Left for
  Emrah" comment.
- **Session:** another session on it (`list_sessions` with `linked: true`): link it and
  say its state. Without that tool, use what the session leaves in git: its claim ref
  (below) and a `pt-<n>` worktree (`git worktree list`); say that live sessions weren't
  checked.
- **Claim:** `gh api repos/easypeasyops/platform/git/matching-refs/heads/claim/` lists the
  `claim/pt-<n>` refs `/platform-ticket-work` holds. Flag a stale one: its ticket is Done, or
  it has no open PR and no live session. Deleting it is Emrah's call.

Flag a status the evidence contradicts: PR merged and Done when holds but still In
Progress, or In Progress with no PR and no recent comment.

## 3. Plan only: priority and sprint

Priority comes from what is true today, not from age:

- **Highest / High:** a risk to prod or security now, something an app or another ticket
  is blocked on, or work in progress.
- **Medium:** wanted next, nothing blocks it.
- **Low:** parked, or waiting on a decision or an event.

Put what can start now in the sprint, highest first, no more than it can finish. Parked
and waiting tickets stay in the backlog.

## 4. Report

Lead with the answer:

1. **Next:** one ticket and why: the highest priority that can start now (not parked,
   waiting or held by another session), from the sprint or the backlog. A backlog one
   needs a sprint move first (Brief offers it, Plan makes it). Two that touch different
   files can run side by side: say so.
2. **Table:** ticket, status, sprint or backlog (Plan: priority was and now), the evidence
   (PR, merged, Done when met, partly or not), the next step and who takes it. Link
   everything the table names: the ticket (`[PT-<n>](https://consultingcem.atlassian.net/browse/PT-<n>)`),
   each PR, CI or GKE run and GitHub issue by its full URL, and a session as
   `[its title](#local_<id>)`. Never a bare `#123` or run ID.
3. **Waiting on Emrah:** what only he can do (merge a prod PR, push a tag, sign in,
   decide), each with the exact command or click.

Quote what you saw and name what you couldn't check. End with `wrap_up`: the recommended
ticket first ("Start PT-93"), then closing one that is ready.
