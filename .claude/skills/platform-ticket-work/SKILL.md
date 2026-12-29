---
name: platform-ticket-work
scope: generic
stage: build
description: Work a Jira ticket end to end, without asking between steps. Start it in Jira, make the change in a worktree, run the checks for what it touched, open the PR with auto-merge, see CI through, then check its "Done when" after the merge, close it with the evidence and clean up. Use when the owner says "start KEY-134", "work on KEY-93", "pick up KEY-150", "do KEY-n", "yes, start it" about a ticket, or "file and start". Not for filing or closing a ticket on its own (/platform-ticket). KEY is the project's Jira key (atlassian.project in platform.yaml).
---

# Work a ticket

Stop only for the owner's calls: a real trade-off, a wrong ticket plan, or what this repo's
part below adds. When you stop, say why in one line, comment on the ticket, and end with `wrap_up`, the
recommended option first. A wrong or uncheckable "Done when" is a reason to stop.

The Atlassian values and the owner, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<key>` is `atlassian.project` (lowercase in branch and ref names), `<context>` is `cluster.context`.

This repo's part of the skill (its checks, its stops, its evidence), which wins where it
says more:

!`cat "$(git rev-parse --show-toplevel)/.claude/project/ticket-work.md"`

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
   title: a ticket can repeat one already shipped). If it is, close it per
   `/platform-ticket` section 4 (no work done: the comment names what covers it), release
   the claim and stop. An item outside this repo (a user-level skill, a memory, a notes
   file) isn't a PR's: do the rest, then name that item in the report as the owner's
   session's step, with the exact change (section 5 step 2 leaves the ticket In Progress
   for it).
4. A branch `<key>-<n>-<slug>` from `origin/main`, in the session's own worktree when it runs in
   one (`git switch -c`: a hook refuses writes to any other worktree); otherwise a new
   worktree on that branch. Never another session's branch.

## 2. Change

Read what this repo's part says to read first. Work found outside the ticket is a new
ticket to propose, not a wider PR.

- **A fix or a new gate:** a test that fails without the change comes first (RED, then
  GREEN), where one can run here; say in the PR when none can.
- **Size:** within the repo's PR rules (CLAUDE.md). Bigger is a stack planned now, each PR
  green on its own, the refactor apart from the behaviour change; say the plan in the
  first PR's description.
- **Never make a check pass by weakening it** (a skipped test, a looser assertion, a
  dropped scan finding): that is the owner's call.

## 3. Check what you touched

Run this repo's checks for the files you touched.

Quote the real result; what you couldn't run goes in the PR description. Run checks so a
failure stops what follows: a check piped into `tail` or `head` passes whatever it found
(the pipe's exit code is the last command's), so run it quietly (`ruff check -q`,
`pytest -q`) under `set -e`, or read its own exit code.

A workflow PR CI doesn't run (the nightly, say): push the branch and dispatch it there
before opening the PR, `gh workflow run <wf> --ref <branch>`, and quote the run's link and
result, so it is proven before the merge. A new workflow file can't be dispatched until it
is on main (`gh workflow run` gets HTTP 404): prove it with a temporary `push` trigger on a
throwaway `<key>-<n>-demo-*` branch, then do the dispatch runs after the merge and delete the
demo branches.

## 4. PR

1. Run the `platform-reviewer` agent on `git diff origin/main...HEAD` (three dots, after
   committing: two dots against a moved `origin/main` shows others' merges as reverts) and
   the draft description.
   Fix each finding, or say in the description why it stands.
2. Title `<key>-<n>: <what is true now>`. The description: what changed and why, what you
   ran, its place in a stack, and what else this repo's part asks it to say.
3. Squash auto-merge, unless this repo's part says to stop for the owner.
4. Comment the PR link on the ticket, and bind the PR (`mcp__ccd_pr__get_status`, then
   `bind_pr` if needed). Without the `ccd_pr` tools (a terminal session), say so in one
   line and suggest `/steward` on the branch.
5. Watch for the merge yourself; never ask the owner whether it merged.
   - **Wait:** a background loop (`run_in_background`) on `gh pr view <n> --json
     state,mergeable` about once a minute, every `gh` call's stderr to `/dev/null` (its
     hints clutter the output). An empty answer is an error to report, not "not merged
     yet". `gh event listen` gets HTTP 403 for this account.
   - **Merged:** go to section 5. **Closed:** say so and stop.
   - **CI:** Auto-fix brings failures to the session. Without it (no `ccd_pr` tools), the
     same loop names a failed check with
     `gh pr checks <n> --json name,bucket --jq '.[] | select(.bucket == "fail") | .name'`
     (no awk field: a skill's arguments replace dollar-number words). A red check is
     `/platform-ci-failure`.
   - **Conflict:** `CONFLICTING` is no failed check, and auto-merge just waits on it.
     Rebase on `origin/main`, keep both sides where both added, rerun the touched files'
     checks and `git push --force-with-lease`. A stacked branch whose base PR was squash
     merged conflicts with its own earlier commits: `git rebase --onto origin/main
     <the base's branch> <this branch>` carries over only this branch's commits.

## 5. After the merge

1. Check each "Done when" item, read only: a file on `origin/main`, a CI time
   (`gh run list`), or the evidence and follow-ups this repo's part names. Evidence counts
   from after the merge only (`/platform-ticket` section 4): a run that includes the merge
   commit, the cluster once it runs that commit.
   An item that fails because the merge broke something (not because it is unfinished):
   undo it first, as this repo's part says, then fix it in a new PR. A CI gate ("a PR that does X is red") is shown on real CI:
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
