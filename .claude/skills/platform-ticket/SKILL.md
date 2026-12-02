---
name: platform-ticket
description: File, start, track and close single PT tickets in Jira outside the ideas flow. Search for a duplicate first, write it in the house format, assign Emrah, put it in the sprint when asked, leave a trail of comments while it is worked, and close with an evidence comment before Done. Use when Emrah says "start PT-134", "work on PT-93", "file a ticket for the Kyverno policy migration", "make a ticket for the CI node CPU headroom", "create a task in jira and move to sprint and then fix it", "yes, file it", "file and start", "create an epic related to this", "add PT-78 to the sprint", "add it to PT-36", "close PT-39 if #167 finished it", "close it with comment", "close pt-116 and pt-121" or "delete pt-89".
---

# One PT ticket

New ideas and a batch of epics are `/platform-ideas`; reading the board is
`/platform-sprint-brief`; planning it is `/platform-board-plan`. This skill is for one
ticket at a time. Outside planning, change only the ticket you are working on: not another
ticket's status, priority, labels or sprint. The summary, description and "Done when" are
Emrah's: edit them only when he asks.

Board: project `PT` on consultingcem.atlassian.net (cloudId
`f13d0ce1-a12f-45b4-823d-4a4524dc8f6f`), through the Atlassian connector. Emrah's
accountId comes from `atlassianUserInfo`. If the connector isn't there, say so and stop.

## 1. Filing

1. **Check the premise.** Look at the repo or the cluster (read only) before you write
   anything. On 2026-12-01, "file a ticket for the Kyverno policy migration" turned out to
   have nothing to migrate. The real gap was the tests running an older Kyverno, and that
   became PT-134. If the premise is wrong, say so, name the real gap, and file only on his
   yes.
2. **Search for a duplicate.** Use `searchJiraIssuesUsingJql` with
   `project = PT AND text ~ "<key words>" ORDER BY created DESC`, and try two or three key
   words. If an open ticket nearly covers it, offer a comment there instead. If a Done one
   covers it, say what it shipped.
3. **Pick the type and the epic.**
   - Type: Story for an outcome, Task for a chore or fix, Bug for an incident, Epic for a
     goal that needs several stories.
   - Parent: the epic it serves. List them with `project = PT AND issuetype = Epic`.
   - When Emrah says "create an epic", name it the way the existing ones are named:
     "<Area>: <what is true when it's done>", as in PT-114 and PT-136.
4. **Write it in the house format.** PT-134, PT-135 and PT-145 are good models.
   - **Summary:** what is true when it's done, as one plain sentence. Don't start it with
     "Add" or "Implement". When the ticket is about an app repo, start with its name, as in
     "links: ...".
   - **Description,** in markdown:
     - `## Problem` (or `## Why`): what's wrong today, with numbers, file paths and PR
       numbers. End with where it was found, such as "Found while writing PT-138's tests
       (#451)".
     - `## Design` (or `## Approach`): a few bullets, then "Not in scope" where it helps.
     - `## Done when`: bullets, each one checkable, such as a test passing, a CI time, a
       cluster metric or a RUNBOOK section.
     - Add `## Starts when` or a "Waits on" line when it depends on another ticket or an
       event. Add `## Needs from Emrah` when only he can provide something.
     - An epic uses `## Goal`, `## Stories, in order`, `## Done when` and `## Not in scope`.
   - **Labels:** reuse labels already on the board: `platform` plus one or two of
     `observability`, `reliability`, `delivery-safety`, `operability`, `ci`, `security`,
     `slo`, `service-chart`, `developer-experience`, `admission-policies`, `docs`. Use
     `incident` for a Bug.
   - **Priority:** Medium, or High for a risk to prod that exists now.
5. **Show it, then file.** Show the summary, epic and Done when. File only on Emrah's yes
   ("yes, file it"). His own request to "create a task" or "create an epic" counts as the
   yes. Use `createJiraIssue` with `projectKey: PT`, `parent`, `labels`, `priority`, and
   `assignee` set to Emrah's accountId.
6. **Sprint:**
   - "Move to sprint", "file and start" or "then fix it": also pass
     `assignToSprint: "active"`. Use the upcoming sprint's id when none is started.
   - Otherwise leave it in the backlog.
   - "Start" means moving it to In Progress (`transitionJiraIssue`, `transitionName:
     "In Progress"`), then carrying it through end to end, as `CLAUDE.md` says under
     "Finishing a ticket".

## 2. Starting and working one

**Before touching a file:**

1. Read it and its comments (`listJiraIssueComments`: reading the issue returns only their
   count). Labelled `parked`, or with a "Waits on" that hasn't happened: ask Emrah first.
   Already In Progress or assigned, and not by you: another session may have it, ask first.
2. Move it to In Progress and assign it to Emrah.
3. Put it in the sprint: the active one, or the upcoming one when none is started.

Then carry it through as `CLAUDE.md` says under "Finishing a ticket". If this checkout is
on another branch or has uncommitted changes, work in a worktree of your own on a
`pt-<n>-<slug>` branch from `origin/main`.

**While it is worked**, the ticket carries what a later reader needs, as comments: a
finding, a decision or a link, not a log of your steps, and no long pasted output.

- When the PR opens: its link, and a line or two on what it does and what you found.
- When you stop with it unfinished or blocked: what is done, what is left, what it waits
  on. Leave it In Progress.
- If "Done when" turns out wrong or too big, say so in a comment and ask. Work you find
  outside the ticket is a new ticket to propose (section 1), not a wider PR.

## 3. Changing one

- **"Add PT-n to the sprint":** use `transitionJiraIssue` with the sprint's `sprintId`
  (find it with `sprint in openSprints()`). Change nothing else.
- **"Add it to PT-n":** if PT-n is an epic, set the ticket's parent to it with
  `editJiraIssue`. A dependency between tickets is a link, not a parent: find
  `createJiraIssueLink` with `discover` and run it through `executeWrite` (for example
  `Blocks`).

## 4. Closing

1. **Read first:** read the ticket and its comments (`listJiraIssueComments`), and find
   the PR (`gh pr view <n> --repo easypeasyops/platform`). For "close PT-n if #m finished
   it", check that the PR merged and that each part of Done when holds, with read-only
   checks only.
2. **Comment first** (`addOrEditJiraIssueComment`). Start with "Done when, checked". Give
   the merged PR with its link and merge commit, then one bullet per Done when item with
   what shows it holds (a run link, a measured number, a file on `main`). Give times in
   America/Los_Angeles. If the evidence covers less than the ticket asked, say so in a
   caveat line, as PT-121's does about 2 days instead of 7.
3. **Then move it** with `transitionJiraIssue` and `transitionName: "Done"`.
4. **Part of it landed:** leave it In Progress, say in the comment what is left, and don't
   close it.
5. **No work was done** (a duplicate, or it no longer applies): the comment says why and
   names the ticket or PR that covers it. Then move it to Done.
6. **"Delete PT-n":** the connector has no delete operation. Give Emrah the path:
   https://consultingcem.atlassian.net/browse/PT-n, then **⋯**, then **Delete**. Offer to
   move it to Done with a one-line "won't do" comment instead.

For several tickets ("close pt-116 and pt-121"), check each one on its own evidence. Close
only the ones that hold.

Report each ticket's key, link, what changed, and anything you didn't do and why. When
the next step is Emrah's, end with `wrap_up`: one question, with the recommended action
as the first button (for example "Start PT-134" or "File it").
