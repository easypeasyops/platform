---
name: platform-ci-failure
scope: generic
stage: build
description: >-
  Find out why a PR's CI failed in one of the org's repos (the platform's, or an app's: any repo holding a platform.lock), classify it (a broken main, a real failure from the change, a flaky check, a runner or infra hiccup, a stale branch or platform pin), then fix it on the PR's branch, rerun the failed jobs, or report. Use when the owner says "274 ci failed", "430 failed", "ci 181 failed", "$164 failed", "kind e2e failed on 157", "merged 174, 175 fails ci" or "check 185 and 186 CI".
---

# A PR's CI failed

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`.

This repo's part of the skill (its repos, its known causes, its owner's calls), which wins
where it says more:

!`cat "$(git rev-parse --show-toplevel)/.claude/project/ci-failure.md"`

The argument is one or more PR numbers, sometimes mistyped (a dollar sign for `#`).

Never write a positional shell variable (a dollar sign and a digit) in this file: the
skill's arguments replace it before Claude reads it, which once turned an `awk` filter into
nonsense. Use `gh --json ... -q` filters.

## 1. Find the repo

The repo the conversation names, or look in all of them: this repo and the others its part
lists (as `$apps`). PR numbers overlap across repos.

```bash
for r in <github.repo> $apps; do
  gh pr view <n> -R <org>/$r --json state,updatedAt,title \
    -q "\"$r \(.state) \(.updatedAt) \(.title)\"" 2>/dev/null; done
```

Take the open one with a failing check; if two fit, ask.

## 2. Is someone on it already?

`mcp__ccd_pr__get_status`: bound here with `monitor.auto_fix` true, carry on here. Another
session watches it (it opened it, or Auto-fix is on there): don't fix in parallel; name
that session, or forward the owner's words to it with SendMessage. Without the `ccd_pr` tools,
check the PR's recent commits and comments for another session's work instead.

## 3. Read the failure

```bash
gh pr checks <n> -R <org>/<repo> --json name,bucket,link \
  -q '.[] | select(.bucket != "pass" and .bucket != "skipping") | "\(.bucket)\t\(.name)\t\(.link)"'
gh run view <run-id> -R <org>/<repo> --log-failed | sed 's/\x1b\[[0-9;]*m//g' \
  | grep -naE '##\[error\]|FAIL|Total: |CVE-|^.{29}E  |Error' | tail -30
```

- The run id follows `/runs/` in the link. Skip a gate job that only fails because
  another did (this repo's part names it).
- Pending isn't failed: say what still runs.
- The jobs API (`gh api repos/<org>/<repo>/actions/jobs/<job-id>/logs`) can come
  back empty for a finished job: use it only while the run goes, with `grep -a`. Read
  around a hit with `sed -n '<a>,<b>p'`.
- No clear error: compare with the job's last green run
  (`gh run list -R <org>/<repo> --workflow <file> --status success -L 1`). What changed
  between them is the short list of causes: the PR's diff, `main`'s new commits, an action
  or dependency version, the runner image (its version is in the job's *Set up job* step).

## 4. Classify it

Check `main` first: `gh run list -R <org>/<repo> --workflow <file> --branch main -L 5`.

- **Broken main:** the same job fails the same way on `main`'s latest run. The PR didn't
  cause it, and every PR will hit it: fix `main` once, in its own PR, then rebase or rerun
  the PRs it blocks. Several PRs red on one error is usually this.
- **Real:** the error is in what the PR touches, and `main` is green.
- **Flaky:** the same job passed on the same commit (a rerun, or another run with the
  same `headSha`: `gh run list -R <org>/<repo> --limit 50 --json databaseId,headSha,conclusion`),
  or this repo's part knows it. Passing on other code doesn't make it flaky. Count how
  often it failed this way in those 50 runs: one flake that keeps coming back is a defect.
- **Infra:** a runner, registry, Sigstore or network error while `main` passed minutes
  before (`gh run list -R <org>/<repo> --workflow ci.yml --branch main -L 5`).
- **Stale:** `main` has the fix (rebase); a CVE every PR hits (fix it in its own PR, then
  rebase); a pin the check expects to have moved.
- **Already fixed:** a red run on `main` (push, schedule or dispatch) can be older than the
  fix for its error. Before calling it open, find a merged PR or Done ticket naming that
  error, then `git merge-base --is-ancestor <fix sha> <the run's headSha>`. If the fix isn't
  an ancestor, the run predates it. A green run that includes the fix is the proof; quote
  both.

## 5. Act

A fix makes the check pass by making the code right, never by making the check weaker:
skipping or deleting a test, loosening an assertion, adding a retry around a real error,
raising a timeout with no cause, or dropping a CVE from a scan. Any of those is the owner's
call, with the evidence for it.

- **Broken main:** one PR against `main` that fixes it (or reverts the change that broke
  it, if that is smaller and its author's work can return later); then rebase or rerun
  the blocked PRs. Don't fix it on each PR's branch.
- **Real:** fix it on the PR's branch in a worktree of that repo, nothing else; run the
  targeted checks, commit, push. A fix that belongs elsewhere is its own PR.
- **Flaky or infra:** `gh run rerun <run-id> -R <org>/<repo> --failed`, once. The
  same failure again is real, or a ticket to propose. A flake seen three or more times in
  the last 50 runs: propose a ticket for its cause, with the run links.
- **Already fixed:** nothing to change; say which fix and which green run show it.
- **Stale:** `git rebase origin/main` and `git push --force-with-lease`, on the PR's own
  branch only. A pin that must move: what this repo's part says.

The owner's call: a failure that needs a design choice, a new ticket, and what this repo's
part adds.

## 6. Report

Lead with the class and repo#PR, then the failing job and step, the error line quoted, the
evidence for the class (the `main` run, the same-commit pass, the fix's ancestry), what you
did (commit or rerun id) and what happens next. A cause this repo's part doesn't list yet:
propose its line under "Known causes", so the next session classifies it in one step. If you pushed or reran and Auto-fix is
off (or the `ccd_pr` tools aren't loaded: then offer `/steward` instead), end with `wrap_up`, "Yes, turn on Auto-fix" first (`mcp__ccd_pr__set_monitor`,
`auto_fix: true`; only for a PR in a repo matching this session's folders, one PR per
session). A decision for them goes there instead, recommended option first.
