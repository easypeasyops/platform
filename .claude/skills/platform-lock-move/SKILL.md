---
name: platform-lock-move
description: >-
  Move the app repos' platform pin (platform.lock and the reusable-workflow SHAs in ci.yml) to a newer platform commit: trigger Renovate's lock PR from the Dependency Dashboard in app-template and hotel_social_posts, and open links' lock PR by hand. Use when Emrah says "183 merged, start the lock move", "move the app locks past #163", "yes, move the links lock", "Yes, move the lock" or "move hotel_social_posts platform.lock to main".
---

# Move the apps' platform lock

An app runs its CI and kind e2e against the platform commit its `platform.lock` names. The
`uses: easypeasyops/platform/...@<sha> # platform.lock` lines in `ci.yml` (and any
`ref: <sha> # platform.lock` checkout) are the same dependency: they always move together.
The lock PR's e2e is where a platform change proves itself on the app (`CLAUDE.md`).
Moving a lock doesn't touch the cluster: the laptop already runs platform `main`.

| App repo | Who moves it | Who merges |
|---|---|---|
| app-template | Renovate, weekly | Renovate, once green (`platformAutomerge: false`) |
| hotel_social_posts | Renovate, early Monday | GitHub squash auto-merge, once green |
| links | Claude, by hand | Emrah (its `CLAUDE.md`: CI PRs are never auto-merged) |

rust-hello has a Renovate config too, with no auto-merge for the lock and no Dependency
Dashboard issue yet: check its open PRs, and say so if it has none.

## 1. The target

1. The commit: platform `main`, or the merge commit of the PR Emrah names ("past #163":
   `gh pr view 163 -R easypeasyops/platform --json state,mergeCommit`). If that PR isn't merged,
   wait. If he names an app PR the move waits on ("183 merged"), confirm it merged first.
2. `main`'s `ci` must be green there:
   `gh api repos/easypeasyops/platform/commits/<sha>/check-runs -q '[.check_runs[]|select(.name=="ci")|.conclusion]|first'`.
3. Each app's current lock, and what lies between:
   ```bash
   gh api repos/easypeasyops/<app>/contents/platform.lock -H "Accept: application/vnd.github.raw" | tail -1
   gh api repos/easypeasyops/platform/compare/<old>...<new> -q '.ahead_by, (.commits[]|.sha[0:7]+" "+(.commit.message|split("\n")[0]))'
   ```
   Already at or past the target: nothing to do. If the new commits touch nothing the app runs,
   say so and ask whether to leave it for Renovate's weekly run.

## 2. Renovate repos: trigger the dashboard

1. Look for an open lock PR:
   `gh pr list -R easypeasyops/<app> --head renovate/easypeasyops-platform-digest --json number,title,url`.
2. Tick the dashboard's "run again" box so Renovate opens or refreshes it now:
   ```bash
   n=$(gh issue list -R easypeasyops/<app> --state open --search "Dependency Dashboard in:title" --json number -q '.[0].number')
   body=$(gh issue view $n -R easypeasyops/<app> --json body -q .body)
   gh issue edit $n -R easypeasyops/<app> --body "$(printf '%s' "$body" | sed 's/- \[ \] <!-- manual job -->/- [x] <!-- manual job -->/')"
   ```
   Then wait for the PR's title to name the new SHA (a background `gh pr list` loop).
3. Its CI is the proof. A red check goes to `/platform-ci-failure`. In hotel_social_posts,
   "aipostit's SLO rules match their spec" fails when `scripts/gen_slo_rules.py`'s output
   changed. Regenerate on Renovate's branch, from `apps/aipostit`, with the platform checked out
   at the new SHA, and push it as its own commit:
   ```bash
   uv run --script <platform at new sha>/scripts/gen_slo_rules.py --spec deploy/prometheus/slos.yaml \
     --values --out deploy/service/slo-rules.values.yaml
   ```
   That changes aipostit prod's alert rules, so ask Emrah before it merges.

## 3. links: by hand

1. Read links' nightly, which runs its kind e2e against platform `main`:
   `gh run list -R easypeasyops/links --workflow ci.yml --event schedule -L 3`. If it's red,
   read why first, because the lock PR would fail the same way.
2. Work in a worktree of the links checkout, never on its `main`:
   ```bash
   L=~/Documents/Claude/Projects/teach_me_python/links
   git -C $L fetch -q origin
   git -C $L worktree add -q -b claude/platform-lock-<new7> $L/.claude/worktrees/lock-<new7> origin/main
   cd $L/.claude/worktrees/lock-<new7> && sed -i '' "s/<old40>/<new40>/g" platform.lock .github/workflows/ci.yml
   git grep -n <old7>   # nothing left
   ```
   Run `uv run pytest -n 0 tests/test_platform_lock.py` from `apps/shortly`.
3. Title: `platform.lock: easypeasyops/platform@<new7> (platform main, with <the change that matters>)`.
   The description says what moves from and to, what changes for shortly's CI, the platform
   commits between, the nightly's result, and "On the cluster: nothing". Don't turn on auto-merge.
4. The kind e2e jobs take 13 to 23 minutes. When one fails because links' own scripts trip on
   the platform change (links #185: `admission-check.sh`, `e2e-appset.py`), fix them in this
   PR, because the lock can't move without them. Say so in the description.
5. If a PR is stacked on the lock PR, retarget it to `main` before the lock PR merges.
   Merging the base deletes its branch and closes the PR on top.

## 4. Report

Give one row per app: the lock from and to, the PR, its CI and who merges. After a merge,
check that `platform.lock` on the app's `main` names the new SHA. Then remove your worktree
and branch. Say times in America/Los_Angeles.

End with `wrap_up` when something is his: links' lock PR is green ("I'll merge it" first), or
Renovate's lock PR changes prod's rules. Auto-fix (`mcp__ccd_pr__set_monitor`) works only for a
PR in a repo that matches this session's folders, one PR per session. Offer it only then.
