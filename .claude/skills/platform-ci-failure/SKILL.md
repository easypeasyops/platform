---
name: platform-ci-failure
stage: build
description: >-
  Find out why a PR's CI failed in one of the org's repos (the platform's, or an app's: any repo holding a platform.lock), classify it (a real failure from the change, a flaky check, a runner or infra hiccup, a stale branch or platform pin), then fix it on the PR's branch, rerun the failed jobs, or report. Use when the owner says "274 ci failed", "430 failed", "ci 181 failed", "$164 failed", "kind e2e failed on 157", "merged 174, 175 fails ci" or "check 185 and 186 CI".
---

# A PR's CI failed

The owner and the Atlassian values, from `platform.yaml` as this skill loads (PT-277):

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>` (PT-279).

The argument is one or more PR numbers, sometimes mistyped (a dollar sign for `#`).

Never write a positional shell variable (a dollar sign and a digit) in this file: the
skill's arguments replace it before Claude reads it, which once turned an `awk` filter into
nonsense. Use `gh --json ... -q` filters.

## 1. Find the repo

The repo the conversation names, or look in all of them: the platform and the app repos,
each org repo holding a `platform.lock` (PT-279). PR numbers overlap across repos.

```bash
apps=$(gh repo list <org> --no-archived -L 200 --json name -q '.[].name' |
  while read -r r; do gh api "repos/<org>/$r/contents/platform.lock" --silent 2>/dev/null && echo "$r"; done)
```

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

- The run id follows `/runs/` in the link. Skip `ci`: the gate fails whenever another job
  does.
- Pending isn't failed: say what still runs (kind e2e takes 13 to 23 minutes).
- The jobs API (`gh api repos/<org>/<repo>/actions/jobs/<job-id>/logs`) can come
  back empty for a finished job (hotel_social_posts #246, app-template #32): use it only
  while the run goes, with `grep -a`. Read around a hit with `sed -n '<a>,<b>p'`. The kind
  e2e prints `ok` and `FAIL:` lines; an image scan prints Trivy's `Total:` and a row per CVE.

## 4. Classify it

- **Real:** the error is in what the PR touches (#274: a test's namespace set; #430:
  check-apps wanted a front-door probe).
- **Flaky:** the job passed on the same code elsewhere
  (`gh run list -R <org>/<repo> --limit 25 --json databaseId,headBranch`, then
  `gh run view <id> --json jobs`). Known: links' `GitOps: analysis runs for the canary: ''`,
  the drill's cleanup Job stuck Pending, an admission refusal reported by the other Kyverno
  policy.
- **Infra:** a runner, registry, Sigstore or network error while `main` passed minutes
  before (`gh run list -R <org>/<repo> --workflow ci.yml --branch main -L 5`).
- **Stale:** `main` has the fix (rebase); a CVE every PR hits (fix it in its own PR, as
  links #182, then rebase); the app's `platform.lock` is behind what the check expects
  (links #157). In hotel_social_posts, "aipostit's SLO rules match their spec" fails when
  the platform's generator changed: regenerate at the lock's commit (`/platform-lock-move`).
- **Already fixed:** a red run on `main` (push, schedule or dispatch) can be older than the
  fix for its error. Before calling it open, find a merged PR or Done ticket naming that
  error, then `git merge-base --is-ancestor <fix sha> <the run's headSha>`. If the fix isn't
  an ancestor, the run predates it. A green run that includes the fix is the proof; quote
  both. PT-158's three red EKS runs had two of these: PT-236's `/openapi/v2` retry and
  PT-241's suspended oncall-drill.

## 5. Act

- **Real:** fix it on the PR's branch in a worktree of that repo, nothing else; run the
  targeted checks, commit, push. A fix that belongs elsewhere is its own PR.
- **Flaky or infra:** `gh run rerun <run-id> -R <org>/<repo> --failed`, once. The
  same failure again is real, or a ticket to propose.
- **Already fixed:** nothing to change; say which fix and which green run show it.
- **Stale:** `git rebase origin/main` and `git push --force-with-lease`, on the PR's own
  branch only. A pin that must move is `/platform-lock-move`.

The owner's call: merging a links code or CI PR (never auto-merged there), a prod env file, a
failure that needs a design choice (links #157's two options), a new ticket.

## 6. Report

Lead with the class and repo#PR, then the failing job and step, the error line quoted, what
you did (commit or rerun id) and what happens next. If you pushed or reran and Auto-fix is
off (or the `ccd_pr` tools aren't loaded: then offer `/steward` instead), end with `wrap_up`, "Yes, turn on Auto-fix" first (`mcp__ccd_pr__set_monitor`,
`auto_fix: true`; only for a PR in a repo matching this session's folders, one PR per
session). A decision for them goes there instead, recommended option first.
