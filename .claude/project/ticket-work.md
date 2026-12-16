# This repo's part of /platform-ticket-work

`/platform-ticket-work` is generic; this file holds what only this platform needs. The skill
loads it after `platform.yaml`, so `<key>`, `<platform>` and `<context>` mean the same here.

## Also stop for

A PR that changes an `apps/<app>/envs/prod.yaml`, and a breaking change for apps (CLAUDE.md:
expand, migrate, contract).

## Examples

- A ticket that repeated shipped work: PT-296 repeated PT-190's cooldown.
- An item outside this repo: PT-292's `/day-start` item, a user-level skill.

## Before the change

Read `docs/DESIGN.md` and `docs/RUNBOOK.md` for the part you touch. A test to write RED then
GREEN goes to the `platform-test-writer` agent (it edits only the tests).

A GIF for a wiki page: record it with Claude in Chrome's GIF recording; if Chrome isn't
reachable, headless Playwright's `record_video_dir`, then ffmpeg (crop, `palettegen`,
`paletteuse`) to a GIF.
A terminal step: a VHS tape (`brew install vhs`) committed under `docs/tapes/`. Set
`Env GIT_PAGER cat` and `Env GH_PAGER cat` (a pager hangs the tape until its timeout), wait
with `Wait+Screen@<timeout> /regex/` on a regex that the typed command can't match, and
check the last frame for secrets before uploading.

## Checks

Docker-free checks on the touched files only; CI runs the rest.

| You touched | Run |
|---|---|
| `tests/`, Python | `uv run pytest -n 0 -m "not integration" <test files>` (pytest doesn't deselect `integration` by default, and those start Docker), `uv run ruff check` and `ruff format --check`, `uv run mypy` on them |
| `tools/servicemonitor/` | from that folder, `uv run pytest <test files>` (it has no pytest-xdist, so no `-n 0`) |
| `scripts/*.sh`, `tools/*/scripts/*.sh` | `shellcheck -x <file>` |
| `charts/service/` | `scripts/chart-golden.sh` (intended change: `UPDATE=1` first) |
| `apps/` | `uv run --script scripts/check-apps.py --out <scratch dir>` |
| `.claude/skills/`, `.claude/agents/` | `scripts/gen_skill_catalog.py`, then `uv run pytest -n 0 tests/test_skill_catalog.py` |
| `scripts/gen_slo_rules.py` | `scripts/test-slo-generator.sh` |
| `infra/` | `terraform fmt -check -recursive infra`; in the changed root, `terraform -chdir=<dir> init -backend=false -input=false -lockfile=readonly`, then `validate` |

## PR

Squash auto-merge, unless it changes an `apps/<app>/envs/prod.yaml`: then say it's ready
for the owner and stop. The description says what it changes on the cluster.

## After the merge

"Done when" evidence here: a deploy (`scripts/app-status.sh <app>-<env>`), a metric or
object on `<context>`. Read the cluster only once Argo CD runs the merge commit: an
Application's `status.sync.revision` is it, and `Synced/Healthy` (`kubectl --context
<context> -n argocd get applications -o custom-columns=NAME:.metadata.name,REV:.status.sync.revision,STATE:.status.sync.status,HEALTH:.status.health.status`).

A merge that broke something reaches prod at once: undo it with a revert PR
(`git revert <merge sha>` on a new branch from `origin/main`, squash auto-merge), never a
hand change on the cluster. An app environment that broke after a platform change it
pinned: `/platform-rollback`. If it touches what apps run, trigger their lock PRs now
(`/platform-lock-move`). A ticket that ends in a release and an ops deploy: tag and deploy
it with `/platform-release` (step 4 for servicemonitor to ops).

## The owner's shell

The owner's shell is zsh, where an unquoted `$list` in a `for` stays one word: write a wait
loop as a bash script (`bash <file>`). The same goes for a diagnosis helper such as
`K="kubectl --context <context>"; $K get pods`: zsh runs `$K` as one word.
