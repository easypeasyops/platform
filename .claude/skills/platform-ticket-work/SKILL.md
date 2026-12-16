---
name: platform-ticket-work
stage: build
description: Work a PT ticket end to end, without asking between steps. Start it in Jira, make the change in a worktree, run the checks for what it touched, open the PR with auto-merge, see CI through, then check its "Done when" after the merge, close it with the evidence and clean up. Use when the owner says "start PT-134", "work on PT-93", "pick up PT-150", "do PT-n", "yes, start it" about a ticket, or "file and start". Not for filing or closing a ticket on its own (/platform-ticket).
---

# Work a ticket

Stop only for the owner's calls: a `prod.yaml` PR, a breaking change for apps, a real
trade-off, or a wrong ticket plan. When you stop, say why in one line, comment on the ticket, and end with `wrap_up`, the
recommended option first. A wrong or uncheckable "Done when" is a reason to stop.

The Atlassian values and the owner, from `platform.yaml` as this skill loads (PT-274, PT-277):

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>` (PT-279), `<key>` is `atlassian.project` (lowercase in branch and ref names), `<context>` is `cluster.context`.

## 1. Start

1. Claim it, before anything else. The claim names this session so `/platform-board` can
   say who holds the ticket: a commit on `origin/main`'s tree whose message is
   `claim <key>-<n>`, then `session: <name> [<ref>]` from `ListAgents`' first line (a
   subagent has no `ListAgents`: `session: <agent type> subagent of <the session that
   briefed you, if the brief names it> (<key>-<n>)`), `kind: desktop`, `terminal` or
   `subagent`, `host: <hostname -s>` and `worktree: <path>`, one per line:
   ```bash
   sha=$(gh api repos/<platform>/git/commits -f message="$msg" \
     -f tree="$(git rev-parse 'origin/main^{tree}')" -f "parents[]=$(git rev-parse origin/main)" --jq .sha)
   gh api repos/<platform>/git/refs -f ref=refs/heads/claim/<key>-<n> -f sha="$sha"
   ```
   The ref is create-only, so only one session can win. A 422 ("Reference already
   exists") means another session holds the ticket: stop and say so, unless the session
   holding it handed the ticket to you (it delegated the work and says the claim is yours).
   Then the claim, its open PR and its worktree are yours: work under them and release the
   claim at the end. Any other error: stop; don't work unclaimed.
2. `/platform-ticket` section 2: read it and its comments, check it isn't parked, waiting
   or held by another session, then In Progress, the owner, the sprint.
   A ticket's state can go stale within minutes. Read it yourself, never from a brief. An open
   PR (`gh pr list --repo <platform> --state open --search "<key>-<n>"`) or a
   `<key>-<n>` worktree (`git worktree list`) also means it's held by another session: stop.
   Then title the session `<key>-<n>: <summary>` (`set_session_title` with `"self"`), so
   session lists show the ticket. A terminal session has no such tool: its claim names it.
3. Turn its "Done when" into the checks you'll run after the merge. Check first that the
   work isn't already done: the ticket Done, a merged `<key>-<n>` PR, or each item already
   true on `origin/main` (grep the files it names, and search Done tickets for the same
   title: PT-296 repeated PT-190's shipped cooldown). If it is, close it per
   `/platform-ticket` section 4 (no work done: the comment names what covers it), release
   the claim and stop. An item outside this repo (a user-level skill, a memory, a notes
   file) isn't a PR's: do the rest, then name that item in the report as the owner's
   session's step, with the exact change (PT-292's `/day-start` item; section 5 step 2
   leaves the ticket In Progress for it).
4. A branch `<key>-<n>-<slug>` from `origin/main`, in the session's own worktree when it runs in
   one (`git switch -c`: a hook refuses writes to any other worktree); otherwise a new
   worktree on that branch. Never another session's branch.

## 2. Change

Read `docs/DESIGN.md` and `docs/RUNBOOK.md` for the part you touch. Work found outside the
ticket is a new ticket to propose, not a wider PR.

A GIF for a wiki page: record it with Claude in Chrome's GIF recording; if Chrome isn't
reachable, headless Playwright's `record_video_dir`, then ffmpeg (crop, `palettegen`,
`paletteuse`) to a GIF.
A terminal step: a VHS tape (`brew install vhs`) committed under `docs/tapes/`. Set
`Env GIT_PAGER cat` and `Env GH_PAGER cat` (a pager hangs the tape until its timeout:
PT-221), wait with `Wait+Screen@<timeout> /regex/` on a regex that the typed command can't
match, and check the last frame for secrets before uploading.

## 3. Check what you touched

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

Quote the real result; what you couldn't run goes in the PR description.

A workflow PR CI doesn't run (the nightly, say): push the branch and dispatch it there
before opening the PR, `gh workflow run <wf> --ref <branch>`, and quote the run's link and
result, so it is proven before the merge. A new workflow file can't be dispatched until it
is on main (`gh workflow run` gets HTTP 404): prove it with a temporary `push` trigger on a
throwaway `<key>-<n>-demo-*` branch, then do the dispatch runs after the merge and delete the
demo branches (PT-293).

## 4. PR

1. Run the `platform-reviewer` agent on `git diff origin/main...HEAD` (three dots, after
   committing: two dots against a moved `origin/main` shows others' merges as reverts) and
   the draft description.
   Fix each finding, or say in the description why it stands.
2. Title `<key>-<n>: <what is true now>`. The description: what changed and why, what you
   ran, its place in a stack, and what it changes on the cluster.
3. Squash auto-merge, unless it changes an `apps/<app>/envs/prod.yaml`: then say it's
   ready for the owner and stop.
4. Comment the PR link on the ticket, and bind the PR (`mcp__ccd_pr__get_status`, then
   `bind_pr` if needed). Without the `ccd_pr` tools (a terminal session), say so in one
   line and suggest `/steward` on the branch.
5. Watch for the merge yourself; never ask the owner whether it merged. Start a background
   wait on the PR's state (`gh pr view <n> --json state` about once a minute,
   `run_in_background`; `gh event listen` gets HTTP 403 for this account: send every `gh`
   call's stderr to `/dev/null` to keep the hint it prints out of the output, and treat an
   empty answer as an error to report, not as "not merged yet") and go to step 5
   when it says `MERGED`. A `CLOSED` PR: say so and stop. CI isn't polled: Auto-fix brings
   failures to the session. Without Auto-fix (no `ccd_pr` tools), the same wait checks CI
   too: `gh pr checks <n> --json name,bucket --jq '.[] | select(.bucket == "fail") | .name'`
   names a failed check (no awk field like the second column here: a skill invoked with
   arguments has its dollar-number words replaced, which garbled the awk form). A red check is `/platform-ci-failure`. It checks the PR
   still merges as well, `--json state,mergeable`: a conflict is no failed check, and
   auto-merge just waits on it (#857 sat `CONFLICTING` after PT-277 and PT-279 merged into
   `platform.yaml` first). On `CONFLICTING`, rebase on `origin/main`, keep both sides where
   both added, rerun the touched files' checks and `git push --force-with-lease`. Write the
   wait as a bash script (`bash <file>`): the shell is zsh, where an unquoted `$list` in a
   `for` stays one word. The same goes for a diagnosis helper such as
   `K="kubectl --context <context>"; $K get pods`: zsh runs `$K` as one word, so put it
   in a bash script too (PT-294).

## 5. After the merge

1. Check each "Done when" item, read only: a file on `origin/main`, a CI time
   (`gh run list`), a deploy (`scripts/app-status.sh <app>-<env>`), a metric or object on
   `<context>`. If it touches what apps run, trigger their lock PRs now
   (`/platform-lock-move`). A ticket that ends in a release and an ops deploy: tag and
   deploy it with `/platform-release` (step 4 for servicemonitor to ops). A CI gate ("a PR that does X is red") is shown on real CI:
   one draft PR per case from `origin/main`, titled `<key>-<n> demo, do not merge: ...`, never
   auto-merged; quote the job's link and error line, then close it with `--delete-branch`.
2. All hold: the evidence goes on the PR as a comment, then close the ticket with it
   (`/platform-ticket` section 4). Some hold: leave it In Progress and say what is left.
   Then count the open tickets, sprint and backlog
   (`project = <key> AND statusCategory != Done AND issuetype != Epic`). Fewer than 10: run
   `/platform-ideas` without being asked. Filing what it proposes still waits for the owner's pick.
3. Remove the worktree you created (not the session's own: leave it on `origin/main`) and
   your local branch, and release the claim:
   `gh api -X DELETE repos/<platform>/git/refs/heads/claim/<key>-<n>`. Release it
   too whenever you stop for good before this step, so another session can pick it up.
4. The session hit friction (a correction from the owner, a hook refusal, a skill step that was
   wrong or missing): run `/platform-learn` and put its proposals in the report.

Report the ticket, the PR, each "Done when" with its evidence, and anything left.
