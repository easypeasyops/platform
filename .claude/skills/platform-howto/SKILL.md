---
name: platform-howto
scope: platform
stage: run
description: Follow any how-to guide in the platform's Confluence space (Add a secret, Add a database, Add an SLO and its alerts, Add a CronJob, Send an app's alerts to Slack, Ship a release as a canary, Remove an app, ...) on a real app, reading the guide live from Confluence instead of a copy. Adds the session's rules on top, defers to a dedicated skill where one exists, and reports a wrong or missing step. Use when the owner says "add a secret to shortly", "give links a database", "add an SLO for aipostit", "did aipostit's purge cronjob run", "send links' alerts to Slack", "ship this release as a canary", "remove rust-hello" or "follow the how-to for ...".
---

# Follow a wiki how-to guide

The guides are the children of the page "How-to guides" in the space `atlassian.space`
(section 1 finds it by title). Read
them live, every time: this skill holds the rules, never a guide's steps. Without the
Atlassian connector, say so and stop.

## 1. Find the guide

The Atlassian values and the owner, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<space>` is `atlassian.space`, `<context>` is `cluster.context`.

List the guides at run time (cloudId `atlassian.cloudId`), by title, not by a page ID
(IDs are one site's): `searchConfluence` with
`space = "<atlassian.space>" AND type = page AND title = "How-to guides"` for its `id`, then
`space = "<atlassian.space>" AND type = page AND parent = <that id> ORDER BY title`.
Match the request to one title. None fits: say which guides there are and stop. Two fit:
ask which.

A dedicated skill wins: hand over to it and stop here.

| Guide | Skill |
| --- | --- |
| My pod was refused | `/platform-pod-refused` |
| Find everything one request logged | `/platform-request-trace` |
| Roll back a release | `/platform-rollback` |
| Move the app's platform.lock | `/platform-lock-move` |

Then read the guide whole (`getConfluenceContent`, `detail: full`, `content_format:
markdown`), and the pages and repo files it links to for the step you're on.

## 2. Follow it, with the session's rules

The guide says what to do; these say how the session does it:

- **Diagnosis is read only:** `kubectl --context <context>` get, describe, logs; quote
  what you saw.
- **A change is a PR.** The app's values, code and runbook live in the app's repo: open the
  PR there, or describe it when the owner wants to. A platform-side step (for example a store
  in `deploy/secrets/app-stores.yaml`) is a PR here, under `CLAUDE.md`'s rules.
- **Secrets by name only.** A step that loads a value (`scripts/load-app-env.sh`) is
  the owner's: give them the command with the key names, never ask for or handle the value.
- **A command that changes the cluster** (`create job`, `annotate`, `rollout restart`,
  `delete`): propose it and wait for their yes. Every destructive step (in "Remove an app",
  each deletion) waits for its own yes; one doesn't cover the next.
- One cluster-loading step at a time (`CLAUDE.md`, The laptop cluster has no spare
  memory).

Check each step's premise before acting on it: the file, value or script the guide names
exists on `main` (here or in the app's repo), and the cluster looks as the guide says.

## 3. A step that is wrong or missing

Don't work around it silently. Say which step, what the guide says and what is true (the
file, command or output that shows it), finish the job the right way if you can, and offer
the fix to the page with `/platform-wiki`; it goes in on their yes.

## 4. Report

The guide followed (linked), the app and environment, each step with what you did or
proposed and its evidence, the PRs opened, what waits on the owner (with the exact command),
and any step of the guide that was wrong.
