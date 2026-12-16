# Working on the platform

Rules for one area load from `.claude/rules/` when you touch its files (policies, charts and
pins, SLO generator, Argo CD, vendored metrics-server, skills and agents).

## This repo is an API

Apps pin this repo's commit SHAs (reusable workflows, `platform.lock`) and the `service`
chart's digest; the app contract is an API.

- A change an app must react to (workflow input renamed or made required, chart value
  removed, stricter policy) is breaking: expand (accept both), migrate the apps, then
  contract. Never in one PR. A workflow input's contract PR is red while an app's `ci.yml`
  still sends it or misses a newly required one (`scripts/check-workflow-inputs.py`). Other
  breaks apps catch on their lock PRs, not here: after a change to what apps run, move their
  locks with `/platform-lock-move`.
- Never rewrite `main`'s history.
- An app's code, values and runbook live in its own repo: describe the change it needs, don't
  make it from here.
- Change `docs/RUNBOOK.md` / `docs/DESIGN.md` in the same PR as what they describe.

## Checks

`ci` in `ci.yml` is the only required check: add every new job to its `needs`. Tests needing
Docker or the network are marked `integration`. Before pushing a change to `apps/`, run
`uv run --script scripts/check-apps.py --out <dir>`.

## Tools that differ by where a session runs

Skills name the desktop app's tools. Where one isn't loaded (a terminal, a cloud session, a
subagent), do this instead:

- `wrap_up`: end with the next steps as a short numbered list, the recommended one first.
- `ListAgents`, `list_sessions`: use what sessions leave in git (claims, worktrees) and say
  live sessions weren't checked. `set_session_title`: skip it; the claim names the session.
- `mcp__ccd_pr__*` (bind, Auto-fix): watch the PR with `/platform-ticket-work`'s `gh` wait,
  or the session's own PR subscription where it has one; suggest `/steward` if installed.
- `mcp__ccd_session_mgmt__search_session_transcripts`: this conversation only; say so.
- Graphify: its prefix depends on the install (`mcp__Graphify__`,
  `mcp__claude_ai_Graphify__`); without it, Grep.

## The laptop cluster has no spare memory

Local tests share the Docker VM with the kind node prod runs on; two loads at once took it
down (2026-11-18). Locally: no Docker-backed tests (kyverno-cli, promtool, amtool), only
`uv run pytest -n 0 <files you touched>` and other Docker-free checks for what changed,
never `scripts/cluster.sh` against the live cluster to try something, and one
cluster-loading step at a time across all sessions and agents. Anything that starts
containers or adds pods is heavy, even one test file (xdist workers multiply it); skip a
heavier run when `kubectl top node` shows memory near 80%. CI runs the rest. Put this
in every subagent's brief: subagents don't read memory.

**Git is the deploy.** Change the cluster only through a PR, never `kubectl apply`/`edit`/
`patch`/`scale`/`delete`. Diagnose with read-only `kubectl --context kind-shortly` and quote
what you saw. A hand-run incident command: propose it, wait for Emrah's yes. Secrets never
go into git, logs, chat or tickets: refer to them by name.

Compact after research or a milestone, never mid-implementation.

## Pull requests

- **No tool attribution** (Emrah): no "Generated with Claude Code" line, session link or
  `---` separator; the description ends with its last point.
- One problem per PR, about 200 changed lines (a guide, not a limit; generated files don't
  count). Bigger changes go as a stack, each PR green on its own (dormant pieces first, then
  the switch), its description saying where it sits. Never mix a refactor and a behaviour
  change.
- **Squash auto-merge on open** (Emrah): a merge reaches the cluster, prod included, at
  once, so the description says what it changes there.
- Ticket PRs are titled `<KEY>-<n>: ...` (KEY is `atlassian.project` in `platform.yaml`).
- Tickets: once Emrah picks a ticket or fix, carry it end to end without asking between
  steps; `/platform-ticket-work` lists the only reasons to stop (Jira alone is
  `/platform-ticket`, the board `/platform-board`).
- Releases: push a tag only on Emrah's go-ahead naming that tag (`/platform-release`).
