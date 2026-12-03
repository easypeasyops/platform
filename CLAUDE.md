# Working on the platform

## This repo is an API

App repos call the reusable workflows and (from 3.2) the `service` chart, pinned by this
repo's commit SHA or the chart's digest. What an app provides and what it gets in return is
the app contract (platform plan): treat it like an API.

- A change an app must react to (a workflow input renamed or made required, a chart value
  removed, a stricter policy) is a breaking change: expand first (accept both), migrate the
  apps, then contract. Never in one PR.
- Never rewrite `main`'s history: apps pin its commit SHAs.
- Admission policies decide what runs in every app's namespaces. A policy change says in the
  PR which images it newly admits or refuses.
- `deploy/policies/` and `scripts/verify-image.sh` (the deploy gate apps run) enforce the same
  provenance rules: change them together (`tests/test_admission_policies.py` checks they agree).

## How a change reaches the apps

The laptop cluster runs this repo's `main` (`scripts/cluster.sh` from a checkout here). An
app's CI runs its kind e2e against the platform commit it pins (links: `platform.lock`,
which also pins the reusable workflows): a change here reaches that e2e when the app moves
its pin, in a PR of its own. So a platform change that an app's e2e would catch is caught
on the app's lock PR, not here. Renovate opens that PR weekly in app-template and
hotel_social_posts, and it auto-merges once green; after a change that touches what apps run,
don't wait for Monday: trigger it from the repo's Dependency Dashboard. links still moves
its lock by hand, but runs its own nightly kind e2e against this repo's `main` (PT-113), so a
change here that breaks links shows the next morning.

## Checks

CI (`ci.yml`): kubeconform on every manifest and on the platform chart rendered three ways,
the metrics-server checksum, `uv run pytest` (tests/, through the platform's own
`reusable-python-check.yml`, so ruff and mypy too), shellcheck (`-x`, entry points only),
actionlint, and terraform fmt, validate (no backend) and tflint on every root configuration
under `infra/` (job `terraform`). Run the Docker-free ones locally before pushing when a change touches them (see
"The laptop cluster has no spare memory" below). `ci` is the one
required check: add every new job to the gate's `needs`. A test that needs Docker or the
network is marked `integration`.

The service chart's behaviour is its golden renders (`charts/service/tests/<app>/<env>.golden.yaml`).
A refactor leaves them byte for byte the same; an intended change regenerates them
(`UPDATE=1 scripts/chart-golden.sh`) in the same PR, and the diff is the review. Golden
files are generated: they don't count toward a PR's size.

`scripts/gen_slo_rules.py` is part of the contract: its output's bytes end up in every app's
goldens and PrometheusRules. Its dependencies are pinned in the script (PEP 723); a change
to its output, or a PyYAML bump, regenerates every fixture's `slo-rules.values.yaml` in the
same PR (`scripts/test-slo-generator.sh` fails on a stale one).

`.claude/catalog.json` lists the project's skills and agents for servicemonitor's Skills tab:
a change under `.claude/skills` or `.claude/agents` regenerates it
(`scripts/gen_skill_catalog.py`) in the same PR (`tests/test_skill_catalog.py` fails on a
stale one).

`deploy/platform/metrics-server/components.yaml` is vendored byte for byte; never edit it.
To bump it, replace it with the upstream release and update `SHA256SUMS` in the same PR.

## The laptop cluster has no spare memory

Local tests share the Docker VM with the kind node that prod runs on, and two loads at once
took it down on 2026-11-18. So, locally: no Docker-backed tests (kyverno-cli, promtool,
amtool containers), `uv run pytest -n 0` on the files you touched only, never
`scripts/cluster.sh` against the live cluster to try something out, and only one
cluster-loading step at a time across sessions and agents. CI runs the rest. Say this in
every subagent's brief: subagents don't read the session's memory.

**Git is the deploy.** Change the cluster through a PR, never with `kubectl apply`, `edit`,
`patch`, `scale` or `delete`; diagnose with read-only `kubectl --context kind-shortly` and
quote what you saw. If an incident needs a hand-run command, propose it and wait for Emrah's
yes. Secrets never go into git, logs, chat or a ticket: refer to them by name.

The `platform` root Application is applied by `cluster.sh`, not synced from git: a change to
`deploy/argocd/platform-root.yaml` reaches the cluster only at the next `up` (or a patch),
so re-apply it before merging anything that depends on it.

## apps/

`apps/<app>/envs/<env>.yaml` is a deploy of the platform's side of an app: a changed chart
digest re-renders that environment on merge. Move a pin only to a released digest (the
release notes have it), staging before prod, one PR per environment. Never edit an app's
values from here: they live in the app's repo. `scripts/check-apps.py` runs in CI; run it
locally (`uv run --script scripts/check-apps.py --out <dir>`) before pushing a change to
`apps/`.

## Releasing the chart

A release is a PR that bumps `charts/service/Chart.yaml`'s `version`, then a
`service/vX.Y.Z` tag on its merge commit. The session can push it, but only when Emrah says
so for that tag; one go-ahead doesn't cover later tags.
`scripts/release-chart.sh` holds the logic `release-chart.yml` runs; change them together.
A published version is immutable: never re-tag, never delete and re-push; a fix is a new
version.

## Pull requests opened by Claude

- **No tool attribution in PR descriptions** (Emrah, 2026-10-29): no "Generated with/by
  Claude Code" line, no claude.ai session link, no `---` separator for one. The description
  ends with its last point. (The session's GitHub connection may append its own footer when
  it writes a PR; that one is outside the session's control.)
- **One problem per PR, small enough to review in one sitting**: aim for about 200 changed
  lines (a sweet spot, not a hard limit). Vendored or generated files don't count, but say
  so in the description.
- A bigger change goes in as a stack: each PR leaves `main` working and CI green on its own
  (dormant pieces first, then the switch that uses them), and its description says where it
  sits in the stack.
- A refactor and a behaviour change never share a PR.
- **Auto-merge once CI is green** (Emrah, 2026-11-12): turn on auto-merge (squash) when
  opening a PR, docs, code, CI, chart and policy alike. A merge here reaches the cluster,
  prod included, right away: say in the description what it changes there. The exception
  is a PR that changes an `apps/<app>/envs/prod.yaml` (the chart prod runs): never
  auto-merge it, Emrah merges it.
- Squash merges only: a PR's commits become one commit on `main`.
- A PR for a ticket names it (`PT-<n>: ...` in the title). `docs/RUNBOOK.md` and
  `docs/DESIGN.md` change in the same PR as what they describe.
- An app's code, values and runbook live in its own repo: describe the change the app needs
  rather than making it from here.

## Finishing a ticket

**End to end, without asking between steps** (Emrah, 2026-11-16). Once Emrah picks a PT
ticket or a fix, carry it all the way: the ticket in the sprint and In Progress, a branch, the
change, targeted tests, the PR with auto-merge, then after the merge check its "Done when"
(CI times, cluster metrics), put the result on the PR and the ticket, move it to Done, and
delete the branch. Stop to ask only for what is Emrah's call: a PR that changes an
`apps/<app>/envs/prod.yaml`, a breaking change for apps, a real trade-off between
approaches, or finding that the ticket's own plan is wrong. `/platform-ticket-work` does
all of it; the Jira side alone (filing, commenting, closing) is `/platform-ticket`, and
the board (brief or plan) is `/platform-board`.

The platform is for learning best practices, not production: problems that only happen
while the laptop sleeps rank low, and a fast loop (CI, cluster, deploys) ranks high.
