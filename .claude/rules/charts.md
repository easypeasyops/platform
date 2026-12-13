---
paths:
  - "charts/**"
  - "scripts/release-chart.sh"
  - "scripts/chart-golden.sh"
  - ".github/workflows/release-chart.yml"
  - "apps/*/envs/*.yaml"
---

# Charts, releases and pins

- Change `scripts/release-chart.sh` and `release-chart.yml` together, in the same PR.
- Regenerate the service chart goldens in the same PR (`UPDATE=1 scripts/chart-golden.sh`);
  a refactor leaves them byte-identical.
- Chart versions are immutable: never re-tag or delete and re-push; a fix is a new version.
- Move an app's chart pin only to a released digest, staging before prod
  (`/platform-chart-pin`).
- Never auto-merge a PR touching `apps/<app>/envs/prod.yaml`: Emrah merges it.
