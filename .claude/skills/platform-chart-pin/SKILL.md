---
name: platform-chart-pin
description: >-
  Move an app's service chart pin (apps/<app>/envs/<env>.yaml) to a released chart version, staging first and then prod, and verify each environment on the cluster. Use when Emrah says "pin staging to 1.5.0", "move aipostit staging to 1.7.1", "move the chart pin to prod", "open prod's PR", "is staging live yet", or "merged it, verify prod". Not for promoting an app's own release (its image digest): that is a PR in the app's repo.
---

# Pin an app to a chart release

This moves the chart an app renders with, not the app's release. The app's image digest
and values live in the app's repo, and promoting them is a PR there (`docs/DESIGN.md`:
"the platform owns how, the app owns what").

Arguments: `<app> <version>`, and optionally `<env>`. The env defaults to the next one
that isn't on that version yet: staging before prod. An app with a single env (`ops`:
deploybot, servicemonitor) has one step.

The pin lives in `apps/<app>/envs/<env>.yaml` under `chart:` (`version` and `digest`).
Rules from `CLAUDE.md`:

- Move a pin only to a released digest whose provenance verifies.
- Staging goes before prod, one PR per environment.
- Never edit the app's values from here.
- A PR that changes `apps/<app>/envs/prod.yaml` is never auto-merged: Emrah merges it.

## 1. Check the release

1. Get the digest from `gh release view service/v<version> --repo easypeasyops/platform`.
   No release means stop, and offer `/platform-chart-release <version>`.
2. Verify it:
   `gh attestation verify oci://ghcr.io/easypeasyops/charts/service@<digest> --owner easypeasyops --signer-workflow easypeasyops/platform/.github/workflows/release-chart.yml`.
   It prints nothing when it passes, so check the exit code: 0 means it verified. If it
   fails, stop and quote the failure.
3. **For prod only:** staging must already be on this digest on `origin/main`, and its
   Application must be Synced and Healthy (step 3). If it isn't, pin staging first.

## 2. The PR

1. Make a branch `chart-pin-<app>-<env>-<version>` from `origin/main`. Set `chart.version`
   and `chart.digest` in `apps/<app>/envs/<env>.yaml`, and change nothing else.
2. Run `uv run --script scripts/check-apps.py --out <scratch dir>` and quote its result.
3. Open the PR with the title `apps: <app> <env> to service chart <version>`. The
   description says:
   - the version it moves from and to;
   - what changes for the app (the release notes' list, or the chart's commits between
     the two tags);
   - that a merge re-renders `<app>-<env>` on the cluster right away.
4. Merging:
   - **staging, ops:** turn on squash auto-merge.
   - **prod:** don't turn on auto-merge. Tell Emrah it's ready for him to merge, with the
     link.

If the app's own repo pins the chart for its kind e2e (`CHART:` in its `ci.yml`), mention
that it should follow in a PR there. That's the app's change, and its lock or Renovate
moves it.

## 3. Verify after the merge

Use read-only checks on `kind-shortly`:

```bash
kubectl --context kind-shortly -n argocd get application <app>-<env> \
  -o jsonpath='{.status.sync.status} {.status.health.status} {.status.sync.revisions[0]} {.status.operationState.finishedAt}{"\n"}'
```

The step is done when:

- the status is Synced and Healthy;
- `revisions[0]` is the new digest;
- the sync finished after the merge.

Also check that the app's pods are Ready with no new restarts:
`kubectl --context kind-shortly -n <app>-<env> get pods`. Argo CD can take a minute after
the merge. Recheck a few times before calling it stuck. If it's stuck, quote the
Application's conditions.

Report the env, version, digest, the PR and when it synced (America/Los_Angeles). If this
was staging, end with `wrap_up` offering prod's PR as the first button. If it was prod,
say every environment of the app is on the new chart.
