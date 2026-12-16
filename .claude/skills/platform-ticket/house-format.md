# The house format

How a ticket or epic is written. `/platform-ticket` and `/platform-ideas` both file with
it. Good models are in this repo's examples (`.claude/project/ticket.md`).

- **Type:** Story for an outcome, Task for a chore or fix, Bug for an incident, Epic for a
  goal that needs several stories.
- **Parent:** the epic it serves. List them with `project = <key> AND issuetype = Epic`: the
  list changes, so don't work from memory.
- **Summary:** what is true when it's done, as one plain sentence of about 60 to 110
  characters. Don't start it with "Add" or "Implement". When the ticket is about an app
  repo, start with its name, as in "links: ...". An epic is named as an outcome too:
  "<Area>: <what is true when it's done>".
- **Description,** in markdown:
  - `## Problem` (or `## Why`): what's wrong or missing today, with the evidence: numbers,
    file paths and PR numbers. Say how it is known: seen live, seen in CI, or read from the
    code only; a gap read from code alone makes confirming it the first "Done when". End
    with where it was found, such as "Found while writing <key>-<n>'s tests (#<pr>)".
  - `## Design` (or `## Approach`): a few bullets, then "Not in scope" where it helps.
  - `## Done when`: bullets, each one checkable by someone who didn't do the work, such as
    a test passing, a CI time, a cluster metric or a RUNBOOK section. Name the number or the
    place to look; "works", "is faster" or "is documented" alone can't be checked.
  - Add `## Starts when` or a "Waits on" line when it depends on another ticket or an
    event, and link that ticket (`Blocks`) so the board sees the order. Add
    `## Needs from the owner` when only they can provide something.
  - An epic uses `## Goal`, `## Stories, in order`, `## Done when` and `## Not in scope`.
- **Labels:** reuse labels already on the board: `platform` plus one or two of
  `observability`, `reliability`, `delivery-safety`, `operability`, `ci`, `security`,
  `slo`, `alerting`, `service-chart`, `developer-experience`, `admission-policies`, `docs`.
  Use `incident` for a Bug.
- **Size:** one PR or a short stack. Bigger is an epic with stories, each shippable on its
  own.
- **Priority:** Medium, or High for a risk to prod that exists now.
- **Assignee:** the owner's accountId (from `atlassianUserInfo`).
