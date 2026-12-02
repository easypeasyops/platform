---
name: platform-sprint-brief
description: Brief Emrah on the active PT sprint and recommend the next ticket. Use when he asks "what is next", "what's next in the sprint", "anything left", "go over in progress tasks", "what is the state of PT-<n>" or "why is PT-<n> still open". Read only; it changes nothing.
---

# Sprint brief

Read the board, check each open ticket against what actually happened, and say what to do
next. This changes nothing: no transitions, comments, sprint moves or new tickets. Offer
those at the end instead.

## 1. Read the sprint

The PT board is on consultingcem.atlassian.net, through the Atlassian connector. If the
connector isn't available, say so and stop.

- Get the cloudId once with `getAccessibleAtlassianResources`.
- Search with `searchJiraIssuesUsingJql` and
  `project = PT AND sprint in openSprints() AND statusCategory != Done ORDER BY status, priority DESC`
  (the full sprint is too big to return in one result). Ask for
  summary, status, priority, labels and assignee. If no sprint is started, use
  `futureSprints()` and say that.
- If the question names one ticket ("state of PT-8"), brief only that one, in full.

## 2. Check each ticket that isn't Done

For each ticket, read its comments with `listJiraIssueComments`, because reading the issue
only returns how many there are. Then look for the evidence:

- **PR:** search for it with `gh pr list --repo easypeasyops/platform --state all --search "PT-<n>"`.
  Is it open, merged or closed? Is CI green? Search the app repos too when the ticket
  names one.
- **Done when:** if the PR merged, check whether each part now holds. Use read-only checks
  only: files on `origin/main`, CI run times, `kubectl --context kind-shortly get ...`,
  and Argo CD sync.
- **Blocked:** a "Waits on" that hasn't happened yet, the `parked` label, or a "Left for
  Emrah" comment that is still open.
- **Session:** if another session is on the ticket (use `list_sessions` with `linked: true`),
  link it and say what state it is in.

Flag a ticket whose status doesn't match the evidence. Examples: its PR merged and Done
when holds, but it is still In Progress. Or it is In Progress with no PR and no recent
comment.

## 3. Report

Keep it short and lead with the answer:

1. **Next:** one recommended ticket and one line on why. Pick the highest priority that
   can start now: not parked, not waiting, not held by another session, and favouring a
   fast loop over problems that only happen while the laptop sleeps. If two can run side
   by side without touching the same files, say so.
2. **Table:** ticket, status, what the evidence shows (PR #, merged or not, Done when
   met, partly met or not), and the next step with who takes it (Claude or Emrah).
3. **Waiting on Emrah:** list anything only he can do, such as merging a prod PR, pushing
   a tag, signing in, or making a decision, each with the exact command or click.

Say times in America/Los_Angeles. Quote what you saw, and name anything you couldn't
check.

End with `wrap_up`. Ask one question, with the recommended ticket as the first button
(for example "Start PT-93"). If a ticket is ready to close, add a second button to close it.
