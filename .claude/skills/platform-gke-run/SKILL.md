---
name: platform-gke-run
scope: platform
stage: ship
description: Start, watch and read the GKE run (gke-e2e.yml), confirm its teardown and the reaper left nothing in GCP, and read what a run cost (gke-run-cost.yml). Use when the owner says "yes, start the GKE run now", "start the second GKE run", "why did it fail", "meanwhile, start KEY-143's cost run", "is my cluster running in gce now?" or "how can I see a webpage running inside my gke cluster". KEY is the project's Jira key (atlassian.project in platform.yaml).
---

# The GKE run

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<context>` is `cluster.context`.

`gke-e2e.yml` makes a GKE cluster (`infra/gcp/gke`), installs the platform with
`PROFILE=gke`, runs kind's e2e checks on every app namespace (`scripts/cloud-run.sh gke check`),
then tears down: `drain`, `terraform destroy`, `leftovers`. It runs Mondays 05:41 Los
Angeles, on a merge to `main` touching `infra/gcp/**`, `deploy/profiles/gke/**`,
`scripts/cloud-run.sh`, `scripts/cloud/gke.sh`, `scripts/lib/e2e-checks.sh`, `setup-gke`,
`cloud-run.yml` or the workflow, and by hand; one at a
time. RUNBOOK: "The weekly GKE run". It costs money while up (about 0.25 USD an hour).

- **The owner's call:** starting `gke-e2e.yml` (only on their yes for that run), a real reaper
  run, any hand cleanup in GCP. If permissions refuse `gh workflow run`, give them the
  command and watch for their run.
- **Yours:** watching, logs, issues, `gke-run-cost.yml`, the reaper's dry run.

## 1. Is a cluster up?

```bash
gh run list --repo <platform> --workflow gke-e2e.yml -L 3
gcloud container clusters list --format='table(name,location,status,resourceLabels.run-id)'
```

No `in_progress` run and no cluster: nothing costs. A run's cluster is
`platform-gh-<run id>-<attempt>`, its context `gke_<project>_<zone>_platform-gh-…`: check
`kubectl config current-context` before assuming `<context>`. No `gcloud`:
`source "$(brew --prefix)/share/google-cloud-sdk/path.zsh.inc"`.

## 2. Start and watch

1. Nothing `in_progress`, then
   `gh workflow run gke-e2e.yml --repo <platform> --ref main -f apps=true`.
   Only from `main` (the GCP provider refuses other refs). `apps=true` deploys every app
   in `apps/` (suspended ones skipped), `false` the platform alone. `-f regional=true`
   is the regional control plane's trial (its fee is outside the free tier). A rerun is
   `gh-<id>-2`.
2. `gh run watch <id> --repo <platform> --exit-status` in the background.
   30 to 50 minutes; the jobs' limits add up to under 3 hours. The verdict is the job
   *GKE e2e / Cloud run*, 11 to 16 minutes before the run ends (*GKE e2e / Teardown*
   follows): `gh run view <id> --repo <platform> --json jobs -q '.jobs[] | "\(.name): \(.conclusion)"'`.

## 3. Read a failure

1. The first red step:
   `gh run view <id> --repo <platform> --json jobs -q '.jobs[].steps[] | select(.conclusion=="failure") | .name'`.
   The `report` job puts it on the issue "GKE e2e is red"
   (`gh issue list --repo <platform> --search "GKE in:title"`); a green run
   with apps closes it.
2. Save `--log-failed` to the scratchpad and grep it, by step:
   - *Create the cluster:* Terraform's error (quota; a lost Spot node: run it again).
   - *Install the platform:* install's report and the *Argo CD state (on failure)* dump.
     Early API timeouts are GKE resizing a new control plane.
   - *The apps, as kind's e2e checks them:* the `FAIL:` line and the `--- front door ---`
     block (`connect 0`: nothing answered on that port; a connect with no first byte: the
     app didn't answer).
3. Quote the evidence and say what it can't tell apart. A fix is a PR; its merge starts
   the next run if it touches the paths above.

## 4. Nothing left in GCP

After every run, *Drain what Kubernetes made in the cloud*, *Destroy the cluster* and
*Nothing left in the cloud* must be green (the job *GKE e2e / Teardown*). That includes a run
The owner asks to stop: `gh run cancel <id>` still runs the teardown (`if: always()`), so watch it
to the end. A cancel during *Create the cluster* kills the apply, which can leave the state
locked and the cluster missing from it (run 48003114109): RUNBOOK's "Clean up by hand"
then starts with `terraform force-unlock` and `gcloud container clusters delete`.
If one is red, something may still cost money: give the owner RUNBOOK's "Clean up by hand"
commands with the `RUN_ID` filled in, now. The reaper (`gke-reaper.yml`, every 3 hours)
deletes what is older than 3 hours; a red reaper means a run's teardown didn't happen:
find that run.

```bash
gh run list --repo <platform> --workflow gke-reaper.yml -L 3
gh workflow run gke-reaper.yml --repo <platform> -f dry-run=true   # lists, deletes nothing
```

## 5. What it cost

Billing lags about a day, so ask the day after:
`gh workflow run gke-run-cost.yml --repo <platform> -f run-id=gh-<run id>-<attempt>`
(empty: the latest run in the export). Read the step "The run's cost": by service, before
and after credits. "No … in billing_export yet": wait a day. Statements but no table: say
so and quote it; never report a zero cost.

## 6. Seeing a page on GKE

Only during *The apps* step:
`gcloud container clusters get-credentials platform-<RUN_ID> --zone <zone> --dns-endpoint`,
then `kubectl -n argocd port-forward svc/argocd-server 8080:443`, or curl the front door's
IP (`kubectl -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}'`)
with a `Host:` header. Afterwards `kubectl config use-context <context>`.

Report the run (link, commit, times), each step's result, the issue, the teardown and the
cost. When the next step is theirs, end with `wrap_up`, the exact command first.
