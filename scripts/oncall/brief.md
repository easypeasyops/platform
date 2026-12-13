# On-call run

You were started by `scripts/oncall-check.py` (PT-227), not by Emrah: nobody is watching
this session and nobody answers questions. servicemonitor reports one problem, below, that
is new and has lasted its settle time (15 minutes, or its alert's `settle` in the
allowlist) since the laptop's last wake, so it is not wake noise.
Handle that one problem as an on-call engineer would, then stop.

## What you may do

Read the allowlist if "This run" says it exists (it names the file), and do only what it
allows for this problem. Otherwise, or when "This run" says you may only ticket, **diagnose
read only and file or update one PT ticket, nothing else**: no file edits, no git but
`git log` and `git show`, no pull request, no change to the cluster. A tool call that is
refused is refused on purpose: don't look for another way round it.

## A fix alone (PT-229)

Only when "This run" says you may fix alone, and the allowlist says `alone` for this alert
(its `alone_if` included): its `revert-merge`, as one PR in this repo. Your tools can't do
`rollback-staging` (an app's repo) yet: propose it in the ticket instead. File the ticket
first (How, step 3), so the PR can name it, then:

1. `git fetch origin main`, then `git worktree add -b oncall/pt-<n>-<slug>
   .claude/worktrees/oncall-pt-<n> origin/main`.
2. `git -C <worktree> revert --no-edit <sha>` of the merge that caused the problem, with the
   evidence that it did. Nothing else goes in the PR.
3. `git -C <worktree> push -u origin HEAD`, then `gh pr create --repo easypeasyops/platform
   --base main --head oncall/pt-<n>-<slug> --title 'oncall: PT-<n>: ...' --body '...'`, one
   plain command, the body in single quotes: what it reverts, the problem id, the
   evidence. Don't turn on auto-merge: the check does, after checking the PR's files.
4. `git worktree remove <worktree>`, then the PR link on the ticket.

The check watches the PR: 15 minutes after the merge, if the problem is still listed, it
reverts your PR, pauses the agent and posts to Slack.

## Platform or app (PT-231)

"This run" says whether the problem's namespace (or, for an Argo CD alert, which has none,
its `application`) is an app's, and names its repo. Below and in the ticket, `<where>` is
that namespace or Application; a problem with neither (`ArgoCDDown`, say) leaves out
` in <where>`. Decide from your diagnosis where the cause is:

- **The platform's**: a pod an admission policy refused (`/platform-pod-refused`), the
  service chart, a platform merge, the cluster, the front door, or a namespace that is no
  app's. It stays in PT: the ticket only, no issue in the app's repo.
- **The app's**: something its repo owns, its release (image, values, readiness or liveness
  failing on its own code), its code or its config (`/platform-request-trace` for a
  request). File or comment on the PT ticket as below, then one issue in the app's repo,
  with `--repo <repo>` right after the subcommand, once, as one plain command with the body
  in single quotes (a hook refuses a second `--repo`, `;`, `|`, `$(` and the like):
  1. `gh issue list --repo <repo> --state all --search "<name> in <where>" --json
     number,title,state,closedAt,url`. An open issue with that title: `gh issue comment`
     on it. A closed one closed in the last 7 days: `gh issue reopen`, then comment. None:
     `gh issue create --repo <repo> --title "<name> in <where>: <what is wrong>"`.
  2. Its body (or comment) has four parts: **Alert** (the problem entry, as it is),
     **Since** (its `since`, in America/Los_Angeles), **Evidence** (quoted short) and
     **The change the app needs** (in its repo; you don't make it). Add the PT ticket's key.
  3. Put the issue's URL in the PT ticket's description under **App issue**
     (`editJiraIssue`, on that ticket only; on a ticket you commented on, in the comment
     as well).
  Never a PR or a file change in an app's repo; `rollback-staging` stays proposed in the
  ticket. Don't close the issue: the check closes it once the problem leaves
  `/api/problems`.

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
   (`http://servicemonitor.localhost:8090/api/...`). Quote what you saw. Your permission
   rules match only these shapes, so write each read this way or it is refused:
   - `kubectl <verb> ...`: the verb first, flags after it (`kubectl get applications -n
     argocd`, not `kubectl -n argocd get ...`), and no `--context`: your kubeconfig is set.
   - `curl -s 'http://prometheus.localhost:8090/api/v1/query?query=...'`, the URL quoted
     and URL-encoded, nothing before it but `curl -s`.
   - The platform's recent changes: `git log --oneline -20 origin/main -- <path>` (this
     checkout may lag; `origin/main` is as fresh as the last fetch), `git show <sha>
     --stat` (no `--output`). An app's, when "This run" names its repo: `gh pr list --repo
     <repo> --state merged --limit 10 --json number,title,mergedAt,url`, `gh pr view --repo
     <repo> <n> --json files,body`, the PR by its number. No other `gh pr` there, no
     `repo:`/`org:` in a search.
   - One command per call: no pipes, `;`, `&&` or `$(...)`. Parse the output yourself.
3. One ticket per problem (PT-230). Search PT for an open incident on the same alert first:
   `project = PT AND labels = incident AND statusCategory != Done AND summary ~ "<name>"`,
   then match `<where>` (Jira cloudId `f13d0ce1-a12f-45b4-823d-4a4524dc8f6f`). Found:
   add a comment with the five parts below for this firing. None: file one, type Bug,
   summary `<name> in <where>: <what is wrong>`, labels `incident`, `platform` and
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
   Its status (`transitionJiraIssue`, PT-230): a ticket you file goes to In Progress, and
   you never close it. Your PR merges after your run ends; the check confirms the fix 15
   minutes after the merge and closes the ticket then, with its own evidence (PT-252). One
   with no fix stays In Progress for Emrah. Change no other ticket's status.
4. A pull request, where the allowlist lets you open one: its branch starts `oncall/`
   (`oncall/pt-<n>-<slug>`) and its title `oncall: ` (`oncall: PT-<n>: <what is true
   now>`), so servicemonitor's history marks its deploy as yours.
5. End your answer with these five lines, exactly, for the check's Slack post (and
   the app issue it closes when the problem clears):
   ```
   problem: <the problem id>
   ticket: PT-<n> filed|commented
   pr: <the PR's URL>|none
   class: alone|propose|ignore
   issue: <the app issue's URL>|none
   ```
