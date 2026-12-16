# This repo's part of /platform-ci-failure

`/platform-ci-failure` is generic; this file holds what only this platform knows. The skill
loads it after `platform.yaml`, so `<org>` means the same here.

## The repos

The platform and the app repos: each org repo holding a `platform.lock`.

```bash
apps=$(gh repo list <org> --no-archived -L 200 --json name -q '.[].name' |
  while read -r r; do gh api "repos/<org>/$r/contents/platform.lock" --silent && echo "$r"; done)
```

## Reading the logs

- `ci` is the gate job: it fails whenever another job does. Skip it.
- kind e2e takes 13 to 23 minutes: pending isn't failed. It prints `ok` and `FAIL:` lines;
  an image scan prints Trivy's `Total:` and a row per CVE.
- The jobs API came back empty for finished jobs in hotel_social_posts #246 and
  app-template #32.

## Known causes

- **Real:** #274 (a test's namespace set), #430 (check-apps wanted a front-door probe). The
  cloud runs' "The canary drill" step: `helm upgrade` refused with a field conflict with
  `rollouts-controller` on `oncall-drill-stable`, after #931; #943 (PT-304) applies the
  drill's releases client-side.
- **Flaky:** links' `GitOps: analysis runs for the canary: ''`, the drill's cleanup Job
  stuck Pending, an admission refusal reported by the other Kyverno policy.
- **Infra:** a kind job's `failed to load image` into the node, then `No such container:
  kind-registry` (Onboarding e2e, Nightly app e2e); apt exiting 100 while installing
  Chromium (servicemonitor layout). Rerun once.
- **Seen, cause not pinned down:** an EKS run's `platform-bootstrap is Synced/Progressing
  after 300s` with `secret "argocd-redis" not found` (2026-12-11, 2026-12-13). Check for a
  later fix before calling it open.
- **Stale:** a CVE every PR hits (fix it in its own PR, as links #182, then rebase). In the
  servicemonitor image's "Scan image", a fixed Debian CVE the base digest doesn't have yet
  goes in the Dockerfile's `--only-upgrade` list until Dependabot moves the digest (#938:
  shadow's CVE-2026-150246). The app's `platform.lock` behind what the check expects (links #157). In hotel_social_posts,
  "aipostit's SLO rules match their spec" fails when the platform's generator changed:
  regenerate at the lock's commit (`/platform-lock-move`). A pin that must move is
  `/platform-lock-move`.
- **Already fixed:** PT-158's three red EKS runs had two of these: PT-236's `/openapi/v2`
  retry and PT-241's suspended oncall-drill.

## The owner's calls

Merging a links code or CI PR (never auto-merged there), a prod env file, a failure that
needs a design choice (links #157's two options).
