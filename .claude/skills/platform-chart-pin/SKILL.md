---
name: platform-chart-pin
scope: platform
stage: ship
description: >-
  Move an app's service chart pin (apps/<app>/envs/<env>.yaml) to a released chart version, staging first and then prod, and verify each environment on the cluster. Use when the owner says "pin staging to 1.5.0", "move aipostit staging to 1.7.1", "move the chart pin to prod", "open prod's PR", "is staging live yet", or "merged it, verify prod". Not for promoting an app's own release (its image digest): that is a PR in the app's repo.
---

# Pin an app to a chart release

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`.

This moves the chart an app renders with; the app's image and values are its own repo's.
Arguments: `<app> <version> [<env>]`. The env defaults to the next one not on that
version, staging before prod; `ops` apps (deploybot, servicemonitor) have one step. The
pin is `chart.version` and `chart.digest` in `apps/<app>/envs/<env>.yaml`.

## 1. Check the release

1. The digest: `gh release view service/v<version> --repo <platform>`. No
   release: stop, and offer `/platform-release`.
2. `gh attestation verify oci://ghcr.io/<org>/charts/service@<digest> --owner <org> --signer-workflow <platform>/.github/workflows/release-chart.yml`
   must exit 0 (it prints nothing when it passes). If it fails, stop and quote it.
3. Prod only: staging is on this digest on `origin/main`, Synced and Healthy (step 3).
   If not, pin staging first. Then wait until staging's pin commit has the status
   `deploy/<app>-staging: success` (`gh api repos/<platform>/commits/<sha>/statuses
   --jq '.[] | .context + " " + .creator.login + " " + .state'`), which the cluster's `staging-status` CronJob posts within 5
   minutes of Healthy. CI checks both: the `apps` job refuses a prod pin to a digest staging
   hasn't had on main or hasn't that status for, unless prod ran the digest before, and
   always to one `apps/<app>/retired-digests.yaml` lists
   (`scripts/check-prod-follows-staging.py`; RUNBOOK, Prod chart pins).
4. What changes for the app: `charts/service/CHANGELOG.md`'s sections after its pinned
   version, up to `<version>`. A major among them: name each removed or renamed value the
   app's values set (the chart's schema refuses unknown values, so `check-apps.py` fails on
   them) and each default that changes what the app renders.

## 2. The PR

1. Branch `chart-pin-<app>-<env>-<version>` from `origin/main`; set the two fields, nothing
   else.
2. `uv run --script scripts/check-apps.py --out <scratch dir>/new`; quote its result. Run
   it once before setting the fields too (`--out <scratch dir>/old`), and
   `diff <scratch dir>/old/<app>-<env>.yaml <scratch dir>/new/<app>-<env>.yaml`: that diff is
   what the cluster will receive.
3. Title `apps: <app> <env> to service chart <version>`. The description: from and to,
   what changes for the app (step 1.4, and the render diff in a line or two: "no change
   but the chart label" is a finding too), and that the merge re-renders `<app>-<env>`
   right away.
4. Staging and ops: squash auto-merge. Prod: no auto-merge; tell the owner it's ready, with
   the link.

If the app's repo pins the chart for its kind e2e (`CHART:` in its `ci.yml`), say it should
follow there; its lock or Renovate moves it.

## 3. Verify after the merge

`scripts/app-status.sh <app>-<env> --expect <digest>` exits 0 (Synced, Healthy, pods
Ready, the new digest), the sync it prints finished after the merge, and restarts didn't
go up. Argo CD can take a minute: recheck before calling it stuck, then quote the
Application's conditions.

## 4. Back out

Not Healthy after the recheck, or the app's alerts fire after the merge: a PR setting the
two fields back to the previous pin (`git log -p -1 -- apps/<app>/envs/<env>.yaml` gives it).
Prod's check lets it through, since prod ran that digest; prod still waits for the owner's
merge. Then verify as in step 3 with the old digest, and read why on staging before trying
again.

Report the env, version, digest, PR and when it synced. After staging, end with `wrap_up`,
prod's PR first; after prod, say every environment is on the new chart.
