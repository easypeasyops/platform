---
name: platform-ticket
scope: generic
stage: plan
description: File, start, track and close single Jira tickets outside the ideas flow: the Jira side. Search for a duplicate first, write it in the house format, assign the owner, put it in the sprint when asked, leave a trail of comments while it is worked, and close with an evidence comment before Done. Use when the owner says "file a ticket for the Kyverno policy migration", "make a ticket for the CI node CPU headroom", "create a task in jira and move to sprint and then fix it", "yes, file it", "create an epic related to this", "add KEY-78 to the sprint", "add it to KEY-36", "close KEY-39 if #167 finished it", "close it with comment", "close KEY-116 and KEY-121" or "delete KEY-89". KEY is the project's Jira key (atlassian.project in platform.yaml).
---

# One ticket

One ticket at a time; the board is `/platform-board`, new ideas `/platform-ideas`. Change
only the ticket you work on. Its summary, description and "Done when" are the owner's: edit
them only when they ask.

The Atlassian values and the owner, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<key>` is `atlassian.project` (lowercase in branch and ref names).

This repo's examples for this skill and its house format:

!`cat "$(git rev-parse --show-toplevel)/.claude/project/ticket.md"`

Project `atlassian.project` on `atlassian.site` (cloudId `atlassian.cloudId`), through
the Atlassian connector; without it, say so and stop. The owner's accountId comes from
`atlassianUserInfo`. The active sprint's id: `executeRead` `listJiraBoards` with
`projectKeyOrId: <key>` gives `atlassian.board`, then `listJiraBoardSprints` with that `boardId`,
`state: active` (`future` for the upcoming one).

## 1. Filing

1. **Check the premise** in the repo or cluster, read only: an ask can rest on a gap
   that isn't there (this repo's examples have one). If it's wrong, name the real gap and file only on their yes.
2. **Duplicates:** `project = <key> AND text ~ "<key words>" ORDER BY created DESC`, with two
   or three key words; Done ones too, and read a Done one's last comment: it may have been
   closed as won't do on purpose, and filing it again reopens a decision the owner made.
   An open one nearly covers it: offer a comment there. A Done one: say what it shipped, or
   why it was dropped. Work in flight without a ticket shows as an open PR:
   `gh pr list --repo <platform> --state open --search "<key words>"`.
3. **Write it** in the [house format](house-format.md), show the summary, epic and Done
   when, and file on their yes ("yes, file it"; "create a task" or "create an epic" is the
   yes): `createJiraIssue` with `projectKey: <key>`, `parent`, `labels`, `priority`,
   `assignee`.
4. **Sprint:** "move to sprint", "file and start" or "then fix it" adds
   `sprint: {"state": "active"}` (`"future"` when none is started); otherwise the backlog.
   A result with `sprintAssignment.assigned: false` still filed the ticket: don't file it
   again, move it as in section 3. "Start" or "file and start" then goes on to `/platform-ticket-work`.
   A bug found while working (the owner, 2026-12-12; no separate bug sprint): it goes in the
   active sprint only when a sprint ticket's "Done when" can't be shown without its fix,
   and the ticket says which; otherwise the backlog with a priority, for `/platform-board`
   to plan. A bug in an app's code is an issue in the app's repo, not a ticket here.

## 2. Starting one, and its trail

Before touching a file:

1. Read it and its comments (`listJiraIssueComments`: the issue gives only their count).
   `parked`, or an unmet "Waits on": ask the owner. In Progress or assigned by someone else:
   another session may have it, ask.
2. In Progress, assigned to the owner, in the active sprint (or the upcoming one): one
   `transitionJiraIssue` with both `targetStatus` and `sprint`. Nothing In Progress stays in
   the backlog (the owner, 2026-12-09). The transition's result doesn't show the sprint:
   read it back with `key = <key>-<n> AND sprint in openSprints()` (one row, or move it again).

While it is worked, comments carry what a later reader needs (findings, decisions, links;
no step log, no pasted output): the PR link with a line on what it does; when you stop
unfinished, what is done, left and waited on (it stays In Progress); a "Done when" that is
wrong or too big, with the question.

## 3. Changing one

- **"Add <key>-n to the sprint":** `transitionJiraIssue` with the sprint's `sprintId`
  (`sprint in openSprints()`); nothing else.
- **"Add it to <key>-n":** an epic becomes its parent (`editJiraIssue`). A dependency is a
  link, not a parent: `createJiraIssueLink` (find it with `discover`, run it with
  `executeWrite`), for example `Blocks`.

## 4. Closing

1. **Read first:** the ticket, its comments and its PR (`gh pr view <n> --repo <platform>`).
   "Close <key>-n if #m finished it": the PR merged and each "Done when" holds, checked read
   only. Evidence counts only from after the merge: a CI or scheduled run whose `headSha`
   includes the merge commit (`git merge-base --is-ancestor <merge sha> <run's headSha>`),
   or the cluster or file as it is now. A run from the PR's branch shows the branch, not
   `main`.
2. **Comment** (`addOrEditJiraIssueComment`): "Done when, checked", the merged PR with link
   and merge commit, then one bullet per item with what shows it (a run link, a number, a
   file on `main`). Evidence that covers less than asked gets a caveat line ("2 days, not 7").
3. **Then** `transitionJiraIssue` with `transitionName: "Done"`.

- Part landed: the comment says what is left; it stays In Progress.
- No work done (a duplicate, no longer applies): the comment says why and names what covers
  it; then Done.
- **"Delete <key>-n":** the connector can't. Give the owner
  `https://<atlassian.site>/browse/<key>-n`, **⋯**, **Delete**, and offer Done with a
  one-line "won't do" instead.
- Several tickets: each on its own evidence; close only those that hold.

Report each ticket's key, link, what changed, and what you didn't do and why. When the
next step is the owner's, end with `wrap_up`, the recommended action first ("File it").
