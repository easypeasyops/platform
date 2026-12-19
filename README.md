# platform

[![CI](https://github.com/easypeasyops/platform/actions/workflows/ci.yml/badge.svg)](https://github.com/easypeasyops/platform/actions/workflows/ci.yml)

How every easypeasyops app is built, released, admitted and run. An app team changes only
its own code, values and the release each environment runs; this repo owns everything else.

## Status

Apps run on the platform each in its own namespaces and from its own repo's values:
shortly ([easypeasyops/links](https://github.com/easypeasyops/links)); deploybot, shortly's
`/shortly` Slack command
([easypeasyops/hotel_social_posts](https://github.com/easypeasyops/hotel_social_posts));
and the platform's own dbcanary and servicemonitor. aipostit and
rust-hello ([easypeasyops/rust-hello](https://github.com/easypeasyops/rust-hello)) were taken
off the platform, their code kept in their repos. The first app started from
[app-template](https://github.com/easypeasyops/app-template), java-hello, went from an empty
repo to staging in 17 minutes and to prod 7 minutes later (PT-48); it was removed to give the
laptop's node memory back (PT-104).

The platform moved here from [easypeasyops/links](https://github.com/easypeasyops/links)
(formerly `statsguy/shortly`) with its history, plan steps 3.1 to 3.5, all done. This repo
is the only copy: Argo CD syncs the platform from here, the laptop cluster is started from a
checkout here, and an app's repo uses it at the commit its `platform.lock` names.

## What's here

| Path | What |
| --- | --- |
| `apps/` | Every app's environments: `apps/applicationset.yaml` generates one Argo CD Application per `apps/<app>/envs/<env>.yaml` (the service chart pinned by digest, values from the app's repo); `apps/<app>/project.yaml` is the app's AppProject. Applied by the `apps` root (`deploy/argocd/apps-{root,project}.yaml`) |
| `charts/service/` | The chart every app deploys with (3.2): Deployment or canary Rollout, HPA, PDB, probes, network policies, monitoring; workers, Redis and secret env beside the app. `tests/<app>/` holds an app's values and the golden render CI checks |
| `.github/workflows/reusable-*.yml` | Reusable workflows (`workflow_call`) an app's CI calls: Python check, image build/scan/smoke test, an app's kind e2e on the platform it pins |
| `deploy/argocd/platform/` | The platform chart (app-of-apps): External Secrets and the secret store, cert-manager, CloudNativePG and its Barman Cloud plugin, Envoy Gateway, Argo Rollouts, metrics-server, kube-prometheus-stack, the blackbox exporter, VictoriaLogs and its log collector, Kyverno and its policies, the backup bucket |
| `deploy/argocd/platform-{root,project}.yaml` | The root Application and the AppProject it runs in |
| `deploy/policies/` | Kyverno admission policies: allowed registries, release provenance |
| `deploy/secrets/` | The secret store (platform plan 4.1): the `secret-store` namespace holds the source of every platform secret; External Secrets copies them to where they are used, through the `platform` ClusterSecretStore (and `backup-bucket`, the bucket's keys only, for the apps' databases). Each app's own keys come through a store of its own (`app-stores.yaml`, added by `scripts/new-app.py staging`), loaded from a dotenv file with `scripts/load-app-env.sh` (or `new-app.py staging --env-file`) |
| `scripts/verify-image.sh` | The deploy gate: an image's release provenance, by the same rule as the provenance policy. An app's deploy script runs it for every registry image |
| `tests/` | pytest: what a schema can't check (pinning, namespaces, ports, policy verdicts through the Kyverno CLI, the deploy gate) |
| `deploy/kind/` | The kind cluster config and the values and manifests the platform installs on it |
| `deploy/platform/metrics-server/` | The vendored metrics-server release, checksum-pinned |
| `scripts/gen_slo_rules.py` | Generates an app's SLO recording rules and burn-rate alerts from its SLO spec, as a values file for the service chart (`--values`) or a plain rule file for promtool. Apps run it with `uv run --script` from their repo root |
| `scripts/cluster.sh`, `scripts/lib/` | Bootstraps the local cluster: Argo CD, then the platform root |

`scripts/cluster.sh` runs from this repo: it bootstraps Argo CD, applies the platform root
(which syncs the platform from this repo) and the apps root.

## CI

`ci.yml` validates every manifest against its schema (the platform chart rendered for
amd64, arm64 and with optional components off), checks the vendored metrics-server
checksum, renders the service chart for every app fixture and diffs it against the
golden files (`scripts/chart-golden.sh`), tests the SLO generator
(`scripts/test-slo-generator.sh`), runs `tests/` with pytest (`uv run pytest`, through
`reusable-python-check.yml`, the same workflow apps call) and runs shellcheck and actionlint.
`ci` is the one required check. The kind end-to-end test runs in links, against the commit links pins.

## Onboarding an app

Before you start, the team (PT-282):

- **A GitHub team** in the org, made by the owner: the script won't create teams. `new-app.py
  create <app> --team <team-slug>` gives it push on the new repo. Without `--team`, `create`
  prints the `gh api` command that does it.
- **Slack:** the team's member IDs in the app's `deploy/alerts.yaml`, so `staging` invites them
  into `#<app>-alerts-staging` and `#<app>-alerts-prod` (PT-270).
- **Where the team tracks its work:** the app repo's issues, or a Jira project the owner sets
  up. App bugs go there, not in PT.

Start from the template,
[easypeasyops/app-template](https://github.com/easypeasyops/app-template): a minimal
service with the whole app contract filled in (release workflow, CI on the reusable
workflows, `platform.lock`, chart values per environment, an SLO spec, an image that runs
as UID 10001 on a read-only root, `/healthz` and `/readyz`), proven by its own CI. Its
README has the steps: create the repo from the template, rename, release `<app>/v0.1.0`.
[scripts/new-app.py](scripts/new-app.py) runs them, and the platform side below, for any
template that follows the same layout: `create`, `staging` and `prod`, each stopping at a wait.
With `--local`, `create` and `staging` change nothing on GitHub (a clone of the template,
the platform side written into the checkout): the nightly runs them so for a throwaway app (PT-209).
It is tested on every PR: [tests/test_new_app.py](tests/test_new_app.py) runs all three steps,
for each template and option, against a fake GitHub
([tests/fake_github.py](tests/fake_github.py): bare git repos, a fake `gh` and `uv` on PATH)
and a model of app-template's layout, then runs `check-apps.py` on the platform PRs' files,
with no network or Docker: `uv run pytest -n 0 tests/test_new_app.py`. A change to the
layout new-app.py expects of a template goes in that model too.
[scripts/install-prereqs.sh](scripts/install-prereqs.sh) installs what that takes (git, gh, uv,
and the laptop cluster's kind, kubectl and Helm) and says what is left for you.

What the app still decides:

- **Its name**: its namespaces (`<app>-staging`, `<app>-prod`) and its image.
- **Its hostnames**: `gateway.hostnames` in each environment's values.
- **Its SLOs**: the objectives and latency threshold in `deploy/prometheus/slos.yaml`.
- **Its environment**: the `env` list in its values, and the keys it reads from its secret
  store (`secretEnv`).
- What else it takes from the chart (a database, Redis, workers, cron jobs, autoscaling,
  canaries): each is documented in [charts/service/values.yaml](charts/service/values.yaml).

Then one folder, reviewed here: `apps/<app>/project.yaml` (the app's repo and its `<app>-<env>`
namespaces) and `apps/<app>/envs/<env>.yaml` per environment. The project lists exactly the
namespaces that have an env file (`tests/test_namespaces.py`), so staging goes in first, and
prod's namespace joins the project in the PR that adds `envs/prod.yaml`:

```yaml
app: <app>
env: staging
chart: { version: 0.1.0, digest: sha256:… } # a released, verified service chart
values:
  repoURL: https://github.com/easypeasyops/<repo>.git
  revision: main
  files: [deploy/service/values.yaml, deploy/envs/staging.yaml] # layered in order
```

Each environment's hostnames also go in `appFrontDoorProbes` in
`apps/front-door-probes.yaml`, so the blackbox exporter probes them through the front door
(CI fails on a hostname it doesn't probe). Its staging and prod namespaces go in the three
`apps` routes of `deploy/kind/monitoring-values.yaml` once its Slack channels exist; until
then the app is in `apps/unrouted-apps.yaml`, with why (CI fails an app in neither). The PR stays in `apps/`, so it skips the app e2e
and its CI takes about a minute.

CI (`apps` job, `scripts/check-apps.py`) checks each env file the way Argo CD will use it: the
project allows it, the digest is a release of that version whose provenance verifies, and the
chart renders with the app's values fetched from its repo (a tool's, in this repo, from the
PR's own checkout). Move a chart pin one environment at
a time, staging first.

## Releasing the service chart

1. A PR bumps `version` in `charts/service/Chart.yaml` (semver: a change an app must react
   to is a major version, from 1.0.0 on).
2. After it merges, tag the merge commit: `git tag service/vX.Y.Z <sha> && git push origin service/vX.Y.Z`.
3. `release-chart.yml` checks the tag (it must match `Chart.yaml`, be on `main`, pass the
   goldens, and be a version not yet published), pushes the chart to
   `oci://ghcr.io/easypeasyops/charts/service`, pulls it back by digest, attests its
   provenance (Sigstore, keyless), verifies the attestation and creates a GitHub Release whose
   notes hold the digest. Apps pin that digest.
4. Renovate moves the pins (`.github/renovate.json5`), one PR per `apps/<app>/envs/<env>.yaml`,
   version and digest together, and CI's `check-apps.py` checks each one. Staging and other
   non-prod envs auto-merge when green (a major version waits for a person). Prod's PR opens
   once that app's staging pin is on `main`, and Emrah merges it.

A published version is never replaced: a fix is a new version. CI rehearses the release on
every PR against a throwaway registry (`chart release rehearsal`).

## Docs

[docs/DESIGN.md](docs/DESIGN.md) is the platform's design: what each part is for and why
it is shaped this way. [docs/RUNBOOK.md](docs/RUNBOOK.md) is its runbook: the local cluster,
Argo CD, admission, the front door, secrets, alerts, metrics, logs and the backup bucket.
