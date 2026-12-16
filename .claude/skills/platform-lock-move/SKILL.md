---
name: platform-lock-move
scope: platform
stage: build
description: >-
  Move the app repos' platform pin (platform.lock and the reusable-workflow SHAs in ci.yml) to a newer platform commit: trigger Renovate's lock PR from the Dependency Dashboard in every app repo (each org repo holding a platform.lock), and open links' lock PR by hand when Renovate can't. Use when the owner says "183 merged, start the lock move", "move the app locks past #163", "yes, move the links lock", "Yes, move the lock" or "move hotel_social_posts platform.lock to main".
---

# Move the apps' platform lock

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`.

`platform.lock`, the `uses: <platform>/...@<sha> # platform.lock` lines in
`ci.yml` and any `ref: <sha> # platform.lock` checkout always move together. Moving a lock
doesn't touch the cluster.

The app repos are the org's repos holding a `platform.lock`; find them, never from
a list:

```bash
apps=$(gh repo list <org> --no-archived -L 200 --json name -q '.[].name' |
  while read -r r; do gh api "repos/<org>/$r/contents/platform.lock" --silent && echo "$r"; done)
```

Renovate moves each lock weekly and merges it once green, except:

| App repo | Who moves it | Who merges |
|---|---|---|
| hotel_social_posts | Renovate, early Monday | GitHub squash auto-merge, once green |
| links | Renovate, weekly (Claude by hand when links has no Dependency Dashboard) | GitHub squash auto-merge, once `ci` is green |

Every app's lock PR auto-merges once green (the owner, 2026-12-09); a new app gets it from
app-template. Each has a Dependency Dashboard (rust-hello's since 2026-12). Renovate's PR
may name a commit a few behind `main` when opened, and may move to `main` before it
merges (oncall-drill #32, 2026-12-14): check the app's `main` after the merge.

## 1. The target

1. Platform `main`, or the merge commit of the PR the owner names ("past #163":
   `gh pr view 163 -R <platform> --json state,mergeCommit`); wait until it
   merges. An app PR the move waits on ("183 merged"): confirm it merged.
2. `ci` is green there:
   `gh api repos/<platform>/commits/<sha>/check-runs -q '[.check_runs[]|select(.name=="ci")|.conclusion]|first'`.
3. Each app's lock (each `<app>` in `$apps`) and what lies between:
   ```bash
   gh api repos/<org>/<app>/contents/platform.lock -H "Accept: application/vnd.github.raw" | tail -1
   gh api repos/<platform>/compare/<old>...<new> -q '.ahead_by, (.commits[]|.sha[0:7]+" "+(.commit.message|split("\n")[0]))'
   ```
   At or past the target: nothing to do. Commits that touch nothing the app runs: ask
   whether to leave it for Renovate's weekly run.
4. What the move asks of the apps: the files between, `gh api repos/<platform>/compare/<old>...<new>
   -q '.files[].filename'`. A reusable workflow (`.github/workflows/reusable-*.yml`) whose
   `workflow_call` inputs changed (one added as required, renamed or removed) needs each
   app's `ci.yml` changed on its lock PR: read that diff and say which apps and what. The
   lock move is the "migrate" of expand, migrate, contract: a platform PR that removes the
   old form waits until every app is past this move.

## 2. Renovate repos: trigger the dashboard

1. An open lock PR:
   `gh pr list -R <org>/<app> --head renovate/<org>-<github.repo>-digest --json number,title,url`.
2. Tick the lock update's own box: outside its schedule the dashboard lists it under
   "awaiting their schedule", and only that box opens the PR now. The "run again" box
   alone just refreshes the dashboard (seen 2026-12-09: no PR until the update's box).
   ```bash
   n=$(gh issue list -R <org>/<app> --state open --search "Dependency Dashboard in:title" --json number -q '.[0].number')
   body=$(gh issue view $n -R <org>/<app> --json body -q .body)
   gh issue edit $n -R <org>/<app> --body "$(printf '%s' "$body" | sed \
     -e 's/- \[ \] <!-- unschedule-branch=renovate\/<org>-<github.repo>-digest -->/- [x] <!-- unschedule-branch=renovate\/<org>-<github.repo>-digest -->/' \
     -e 's/- \[ \] <!-- manual job -->/- [x] <!-- manual job -->/')"
   ```
   Then wait in the background for the PR's title to name the new SHA (minutes).
3. Its CI is the proof; a red check is `/platform-ci-failure`. In hotel_social_posts,
   "aipostit's SLO rules match their spec" fails when `gen_slo_rules.py`'s output changed:
   on Renovate's branch, from `apps/aipostit`, with the platform checked out at the new
   SHA, regenerate and push as its own commit:
   ```bash
   uv run --script <platform at new sha>/scripts/gen_slo_rules.py --spec deploy/prometheus/slos.yaml \
     --values --out deploy/service/slo-rules.values.yaml
   ```
   That changes aipostit prod's alert rules: ask the owner before it merges.

## 3. links: Renovate, or by hand

1. Links' nightly runs its kind e2e against platform `main`:
   `gh run list -R <org>/links --workflow ci.yml --event schedule -L 3`. Red: read
   why first; the lock PR would fail the same way.
2. links has a Dependency Dashboard issue: section 2, then step 4 here. None (Renovate
   isn't running there): by hand, in a worktree, never on links' `main`:
   ```bash
   L=~/Documents/Claude/Projects/teach_me_python/links
   git -C $L fetch -q origin
   git -C $L worktree add -q -b claude/platform-lock-<new7> $L/.claude/worktrees/lock-<new7> origin/main
   cd $L/.claude/worktrees/lock-<new7> && sed -i '' "s/<old40>/<new40>/g" platform.lock .github/workflows/ci.yml
   git grep -n <old7>   # nothing left
   ```
   Then `uv run pytest -q tests/test_platform_lock.py` from `apps/shortly` (links has no
   xdist: `-n 0` is refused).
3. Title `platform.lock: <platform>@<new7> (platform main, with <the change that matters>)`.
   The description: from and to, what changes for shortly's CI, the platform commits
   between, the nightly's result, "On the cluster: nothing". Squash auto-merge, as
   Renovate's would.
4. When the kind e2e (13 to 23 minutes) fails because links' own scripts trip on the
   change (links #185: `admission-check.sh`, `e2e-appset.py`), fix them on the lock PR's
   branch, Renovate's or yours, and say so: the lock can't move without them.
5. A PR stacked on the lock PR: retarget it to `main` before the lock PR merges, or the
   merge closes it.

## 4. Report

One row per app: lock from and to, the PR, its CI, who merges. After a merge, check the
app's `main` names the new SHA and its next `ci` run there is green
(`gh run list -R <org>/<app> --branch main -L 3`), then remove your worktree and branch.
A move that turns an app's `main` red: revert the lock PR in that app's repo (a PR, squash
auto-merge), so the app is back on the old lock, and read why before moving it again. When
this move was the migrate step, say whether every app is past it, so the contract PR can go.

End with `wrap_up` when something is theirs: Renovate's PR changes prod's rules. Offer Auto-fix (`mcp__ccd_pr__set_monitor`; without the `ccd_pr` tools, `/steward`) only
for a PR in a repo matching this session's folders, one PR per session.
