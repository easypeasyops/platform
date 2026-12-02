---
name: platform-ci-failure
description: >-
  Find out why a PR's CI failed in one of easypeasyops' repos (platform, links, hotel_social_posts, app-template, rust-hello), classify it (a real failure from the change, a flaky check, a runner or infra hiccup, a stale branch or platform pin), then fix it on the PR's branch, rerun the failed jobs, or report. Use when Emrah says "274 ci failed", "430 failed", "ci 181 failed", "$164 failed", "kind e2e failed on 157", "merged 174, 175 fails ci" or "check 185 and 186 CI".
---

# A PR's CI failed

The argument is a PR number, sometimes more than one, sometimes with a typo (a dollar sign for `#`).

No positional shell variables (a dollar sign followed by a digit) in this file: the skill's
arguments replace them before Claude reads it, which once turned an `awk` filter into nonsense.
Use `gh --json ... -q` filters instead.
Rules from `CLAUDE.md` hold for every repo: local tests share the Docker VM with the kind
node, so run only `uv run pytest -n 0 <the files you touched>`; no Docker-backed or
`integration` tests, no `scripts/cluster.sh`. CI runs the rest.

## 1. Find the repo

If the conversation already names the PR (this session's own PR, or one just discussed), use
that repo. Otherwise look in every repo; numbers overlap (platform is in the 400s, links and
hotel_social_posts in the 100s and 200s, app-template and rust-hello lower):

```bash
for r in platform links hotel_social_posts app-template rust-hello; do
  gh pr view <n> -R easypeasyops/$r --json state,updatedAt,title \
    -q "\"$r \(.state) \(.updatedAt) \(.title)\"" 2>/dev/null; done
```

Take the open one with a failing check. If two fit, ask which.

## 2. Auto-fix first

Call `mcp__ccd_pr__get_status`. If this session is bound to the PR and `monitor.auto_fix` is
true, the app wakes this session on CI failures: carry on here. If another session watches
the PR (it opened it, or Auto-fix is on there), don't fix it in parallel: say which session
has it, or forward Emrah's words to it with SendMessage.

## 3. Read the failure

```bash
gh pr checks <n> -R easypeasyops/<repo> --json name,bucket,link \
  -q '.[] | select(.bucket != "pass" and .bucket != "skipping") | "\(.bucket)\t\(.name)\t\(.link)"'
gh run view <run-id> -R easypeasyops/<repo> --log-failed | sed 's/\x1b\[[0-9;]*m//g' \
  | grep -naE '##\[error\]|FAIL|Total: |CVE-|^.{29}E  |Error' | tail -30
```

The run id is the number after `/runs/` in the link.

- Skip the `ci` job: it is the gate and fails whenever another job does.
- Pending isn't failed: say what is still running. The kind e2e jobs take 13 to 23 minutes.
- Read a finished run with `gh run view --log-failed`. The jobs API
  (`gh api repos/easypeasyops/<repo>/actions/jobs/<job-id>/logs`) can come back empty for a
  finished job (hotel_social_posts #246, app-template #32); use it only while the run is
  still going, with `grep -a`. Then read around the line (`sed -n '<a>,<b>p'`). The kind e2e
  prints `ok` and `FAIL:` lines; an image scan prints Trivy's `Total:` line and a table row
  per CVE.

## 4. Classify it

- **Real, from the change:** the error is in what the PR touches, such as a test assertion
  (#274: a namespace set) or a check the change trips (#430: check-apps wanted a front-door probe).
- **Flaky:** the same job passed on the same code elsewhere. List its recent outcomes:
  `gh run list -R easypeasyops/<repo> --limit 25 --json databaseId,headBranch`, then each run's
  job conclusion with `gh run view <id> --json jobs`. Known ones: links' `GitOps: analysis runs
  for the canary: ''`, the drill's cleanup Job stuck Pending, an admission refusal reported by
  the other Kyverno policy.
- **Infra:** a runner, registry, Sigstore or network error, while `main` passed the same test
  minutes before (`gh run list -R easypeasyops/<repo> --workflow ci.yml --branch main -L 5`).
- **Stale:** `main` already has the fix (rebase), the image scan fails on a CVE that every PR
  hits (fixed in its own PR, as links #182, then rebase), or the app's `platform.lock` is
  behind what the check expects (links #157). In hotel_social_posts, "aipostit's SLO rules
  match their spec" fails when the platform's generator changed: regenerate at the lock's
  commit, as in `/platform-lock-move`.

## 5. Act

- **Real:** fix it on the PR's branch, in a worktree of that repo, and change nothing else.
  Run the targeted checks, then commit and push; CI reruns. A fix that belongs elsewhere (a
  CVE, another repo) is its own PR.
- **Flaky or infra:** `gh run rerun <run-id> -R easypeasyops/<repo> --failed`. Rerun once. If
  it fails the same way again, it is not flaky: treat it as real, or propose a ticket.
- **Stale:** `git rebase origin/main` and `git push --force-with-lease`, on the PR's own
  branch only. A pin that has to move goes to `/platform-lock-move`.

Emrah's call: merging a links code or CI PR (its `CLAUDE.md`: never auto-merged), a PR that
changes a prod env file, a failure that needs a design choice (links #157's two options), and
a new ticket.

## 6. Report

Lead with the class and the repo#PR. Then give the failing job and step, the error line
quoted, what you did (the commit or the rerun's run id) and what happens next. Say times in
America/Los_Angeles.

If you pushed a fix or reran a job and Auto-fix is off, end with `wrap_up` asking whether to
turn it on, with "Yes, turn on Auto-fix" as the first button. That's
`mcp__ccd_pr__set_monitor` with `auto_fix: true`. It works only for a PR in a repo that matches
this session's folders, and only for one PR per session. If the failure needs his decision,
ask that instead, recommended option first.
