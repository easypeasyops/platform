# Working on the platform

The platform is for learning best practices, not production: a fast loop (CI, cluster,
deploys) ranks high; problems that only happen while the laptop sleeps rank low.

## This repo is an API

Apps pin this repo's commit SHAs (reusable workflows, `platform.lock`) and the `service`
chart's digest; the app contract is an API.

- A change an app must react to (workflow input renamed or made required, chart value
  removed, stricter policy) is breaking: expand (accept both), migrate the apps, then
  contract. Never in one PR. Apps catch breaks on their lock PRs, not here: after a change
  to what apps run, move their locks with `/platform-lock-move`.
- Never rewrite `main`'s history.
- A policy change says in the PR which images it newly admits or refuses.
- An app's code, values and runbook live in its own repo: describe the change it needs, don't
  make it from here.

## Change together, in the same PR

- `deploy/policies/` and `scripts/verify-image.sh` (`tests/test_admission_policies.py`).
- `scripts/release-chart.sh` and `release-chart.yml`.
- `docs/RUNBOOK.md` / `docs/DESIGN.md` and what they describe.
- Generated files (they don't count toward PR size): service chart goldens
  (`UPDATE=1 scripts/chart-golden.sh`; a refactor leaves them byte-identical),
  `slo-rules.values.yaml` fixtures after any `scripts/gen_slo_rules.py` output change or
  PyYAML bump (`scripts/test-slo-generator.sh`), and `.claude/catalog.json` after a change
  under `.claude/skills` or `.claude/agents` (`scripts/gen_skill_catalog.py`).

Never edit `deploy/platform/metrics-server/components.yaml` (vendored): bump it by replacing
it with the upstream release plus `SHA256SUMS`.

## Checks

`ci` in `ci.yml` is the only required check: add every new job to its `needs`. Tests needing
Docker or the network are marked `integration`. Before pushing a change to `apps/`, run
`uv run --script scripts/check-apps.py --out <dir>`.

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

The `platform` root Application syncs from git (`deploy/argocd/root/`, rendered by the
`platform-bootstrap` Application that `cluster.sh` applies): a change to it lands on merge.
Only a change to `deploy/argocd/platform-bootstrap.yaml` itself waits for the next `up`.

## Releases and pins

Chart versions are immutable: never re-tag or delete and re-push; a fix is a new version.
Push a tag only on Emrah's go-ahead naming that tag (`/platform-release`). Move an app's
chart pin only to a released digest, staging before prod (`/platform-chart-pin`).

## Pull requests

- **No tool attribution** (Emrah): no "Generated with Claude Code" line, session link or
  `---` separator; the description ends with its last point.
- One problem per PR, about 200 changed lines (a guide, not a limit). Bigger changes go as a
  stack, each PR green on its own (dormant pieces first, then the switch), its description
  saying where it sits. Never mix a refactor and a behaviour change.
- **Squash auto-merge on open** (Emrah): a merge reaches the cluster, prod included, at
  once, so the description says what it changes there. Never auto-merge a PR touching
  `apps/<app>/envs/prod.yaml`: Emrah merges it.
- Ticket PRs are titled `PT-<n>: ...`.

## Tickets

Once Emrah picks a PT ticket or fix, carry it end to end without asking between steps
(`/platform-ticket-work`); stop only for his calls: a `prod.yaml` PR, a breaking change for
apps, a real trade-off, or a wrong ticket plan. Jira alone is `/platform-ticket`, the board
`/platform-board`.
