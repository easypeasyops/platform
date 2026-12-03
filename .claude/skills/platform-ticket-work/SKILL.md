---
name: platform-ticket-work
description: Work a PT ticket end to end, without asking between steps. Start it in Jira, make the change in a worktree, run the checks for what it touched, open the PR with auto-merge, see CI through, then check its "Done when" after the merge, close it with the evidence and clean up. Use when Emrah says "start PT-134", "work on PT-93", "pick up PT-150", "do PT-n", "yes, start it" about a ticket, or "file and start". Not for filing or closing a ticket on its own (/platform-ticket).
---

# Work a PT ticket

`CLAUDE.md` ("Finishing a ticket") is the rule: once Emrah picks a ticket, carry it all the
way. Stop only for what is his call:

- a PR that changes an `apps/<app>/envs/prod.yaml`;
- a breaking change for apps (expand, migrate, contract: never one PR);
- a real trade-off between approaches;
- finding that the ticket's own plan or "Done when" is wrong.

When you stop, say why in one line, comment on the ticket (`/platform-ticket`), and end
with `wrap_up`, the recommended option first.

## 1. Start

1. Do `/platform-ticket` section 2: read the ticket and its comments, check it isn't
   parked, waiting or held by another session, then In Progress, assigned to Emrah, in
   the sprint.
2. Its "Done when" is the goal. Write it down now as the checks you'll run after the
   merge; if an item can't be checked, that's a "Done when" to raise, not to guess.
3. Work in a worktree of your own on `pt-<n>-<slug>` from `origin/main`. Never on another
   session's branch or uncommitted changes.

## 2. Change

- Read `docs/DESIGN.md` and `docs/RUNBOOK.md` for the part you touch. For code structure
  (where a symbol is, who calls it, what a change breaks), ask Graphify first
  (`easypeasyops/platform`); config (YAML, chart values, policies, workflows, Terraform)
  you search and read.
- One problem per PR, about 200 changed lines. Bigger is a stack: dormant pieces first,
  each PR green on its own. A refactor and a behaviour change are separate PRs.
- Docs (`RUNBOOK.md`, `DESIGN.md`) change in the same PR as what they describe.
- Work found outside the ticket is a new ticket to propose, not a wider PR.

## 3. Check what you touched

Locally only what is Docker-free, on the files you touched (`CLAUDE.md`: the laptop
cluster has no spare memory). CI runs the rest.

| You touched | Run |
|---|---|
| `tests/`, Python | `uv run pytest -n 0 <test files>`, `uv run ruff check` and `ruff format --check`, `uv run mypy` on them |
| `scripts/*.sh`, `tools/*/scripts/*.sh` | `shellcheck -x <file>` |
| `charts/service/` | `scripts/chart-golden.sh`; an intended change: `UPDATE=1 scripts/chart-golden.sh` |
| `apps/` | `uv run --script scripts/check-apps.py --out <scratch dir>` |
| `.claude/skills/`, `.claude/agents/` | `scripts/gen_skill_catalog.py`, then `uv run pytest -n 0 tests/test_skill_catalog.py` |
| `scripts/gen_slo_rules.py` | `scripts/test-slo-generator.sh` |
| `infra/` | `terraform fmt -check -recursive infra`; in the root you changed, `terraform -chdir=<dir> init -backend=false -input=false -lockfile=readonly` then `validate` (as `ci.yml`'s `terraform` job) |

Quote the real result. Something you couldn't run goes in the PR description.

## 4. PR

1. Title `PT-<n>: <what is true now>`. The description says what changed, why, what you
   ran, where it sits in a stack, and what it changes on the cluster (a merge reaches
   prod within a minute). No tool attribution.
2. Turn on squash auto-merge, except for a PR that changes an `apps/<app>/envs/prod.yaml`:
   that one is Emrah's to merge, so say it's ready and stop there.
3. Comment the PR link on the ticket (`/platform-ticket`), and bind the PR to the session
   (`mcp__ccd_pr__get_status`, then `bind_pr` if needed).
4. Wait for the merge in the background, not by polling. A red check is
   `/platform-ci-failure`.

## 5. After the merge

1. Check each "Done when" item, read only, with evidence: a file on `origin/main`, a CI
   run's time (`gh run list`), a deploy (`scripts/app-status.sh <app>-<env>`), a metric
   or object on `kind-shortly`. A change that touches what apps run: trigger the app
   repos' lock PRs now (`/platform-lock-move`), not on Monday.
2. Every item holds: put the evidence on the PR as a comment, then close the ticket with
   it (`/platform-ticket` section 4). Part of it holds: leave the ticket In Progress and
   say what is left.
3. Clean up: remove your worktree and delete the local branch (GitHub deletes the remote
   one on merge).

Report the ticket, the PR, each "Done when" with its evidence, and anything left. Say times
in America/Los_Angeles.
