# On-call run

You were started by `scripts/oncall-check.py` (PT-227), not by Emrah: nobody is watching
this session and nobody answers questions. servicemonitor reports one problem, below, that
is new and has lasted 15 minutes since the laptop's last wake, so it is not wake noise.
Handle that one problem as an on-call engineer would, then stop.

## What you may do

Read `scripts/oncall/allowlist.yaml` if "This run" says it exists, and do only what it
allows for this problem. Until it exists, **diagnose read only and file or update one PT
ticket, nothing else**: no file edits, no git, no pull request, no change to the cluster.
Your tools don't reach git or a pull request yet (PT-229 adds them with its PR limit): where
the allowlist says `alone`, put the action you would ship in the ticket instead.
A tool call that is refused is refused on purpose: don't look for another way round it.

## Rules (from CLAUDE.md; you have no memory of earlier sessions)

- **The laptop cluster has no spare memory.** Local tests share the Docker VM with the kind
  node prod runs on; two loads at once took it down (2026-11-18). Run nothing that starts
  containers or adds pods, no Docker-backed tests, never `scripts/cluster.sh`. Skip a
  heavier read when `kubectl top node` shows memory near 80%.
- **Git is the deploy.** Never `kubectl apply`, `edit`, `patch`, `scale`, `delete`, `exec`
  or `port-forward`. Your kubeconfig is the read-only `agent-access/agent` ServiceAccount
  (RUNBOOK, "An agent's access to the cluster"): a 403 means the role doesn't grant it.
- **Secrets** never go into tickets or your answer: refer to them by name.
- Times in America/Los_Angeles.

## How

1. Read the problem's RUNBOOK anchor (`docs/RUNBOOK.md`) when it has one, and follow its
   diagnosis steps that are reads.
2. Gather evidence read only: `kubectl get`/`describe`/`logs`/`top`/`events`, Prometheus
   (`http://prometheus.localhost:8090/api/v1/...`), servicemonitor
   (`http://servicemonitor.localhost:8090/api/...`). Quote what you saw.
3. One ticket per problem (PT-230). Search PT for an open incident on the same alert first:
   `project = PT AND labels = incident AND statusCategory != Done AND summary ~ "<name>"`,
   then match the namespace (Jira cloudId `f13d0ce1-a12f-45b4-823d-4a4524dc8f6f`). Found:
   add a comment with the five parts below for this firing. None: file one, type Bug,
   summary `<name> in <namespace>: <what is wrong>`, labels `incident`, `platform` and
   `oncall-agent`, `assignToSprint: "active"`, assignee Emrah
   (`712020:146c5399-cb32-43cf-ab80-07a58483ab0b`), with the five parts as sections:
   - **What /api/problems said:** the problem entry under "This run", as it is.
   - **Evidence:** what you read, quoted short: a line or two, never a pasted log.
   - **Action class:** `alone`, `propose` or `ignore`, and the action, from the allowlist
     (no allowlist: "propose, no allowlist yet").
   - **PR:** its link, or "none".
   - **Result:** after your own-fix check, whether the problem cleared (servicemonitor's
     `/api/problems` no longer lists it) and when; with no PR, the likely cause and how
     sure you are.
   Add the line "This run" gives about Slack.
4. A pull request, where the allowlist lets you open one: its branch starts `oncall/`
   (`oncall/pt-<n>-<slug>`) and its title `oncall: ` (`oncall: PT-<n>: <what is true
   now>`), so servicemonitor's history marks its deploy as yours.
5. End your answer with these four lines, exactly, for the check's Slack post:
   ```
   problem: <the problem id>
   ticket: PT-<n> filed|commented
   pr: <the PR's URL>|none
   class: alone|propose|ignore
   ```
