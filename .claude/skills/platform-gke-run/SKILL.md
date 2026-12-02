---
name: platform-gke-run
description: Start, watch and read the GKE run (gke-e2e.yml), confirm its teardown and the reaper left nothing in GCP, and read what a run cost (gke-run-cost.yml). Use when Emrah says "yes, start the GKE run now", "start the second GKE run", "why did it fail", "meanwhile, start PT-143's cost run", "is my cluster running in gce now?" or "how can I see a webpage running inside my gke cluster".
---

# The GKE run

`gke-e2e.yml` makes a GKE cluster (`infra/gcp/gke`), installs the platform with
`PROFILE=gke`, runs kind's e2e checks on every app namespace (`scripts/gke-run.sh check`),
then tears down: `drain`, `terraform destroy`, `leftovers`. It runs Mondays 05:41 Los
Angeles, on a merge to `main` touching `infra/gcp/**`, `deploy/profiles/gke/**`,
`scripts/gke-run.sh`, `scripts/lib/e2e-checks.sh` or the workflow, and by hand; one at a
time (a new one queues). Reference: RUNBOOK.md, "The weekly GKE run". A run costs money
while it's up (DESIGN.md estimates 0.25 USD for an hour; `gke-run-cost.yml` measures it):

- **Emrah's call:** starting `gke-e2e.yml`, a real (not dry) reaper run, and any hand
  cleanup in GCP. Start one only on his yes for that run. If the permission check refuses
  `gh workflow run gke-e2e.yml`, give him the command and watch for his run.
- **Yours:** watching, reading logs and issues, `gke-run-cost.yml` and the reaper's dry
  run. Both only read.
- Never run `scripts/cluster.sh` from here: the workflow does the install.

## 1. Is a cluster up now?

```bash
gh run list --repo easypeasyops/platform --workflow gke-e2e.yml -L 3
gcloud container clusters list --format='table(name,location,status,resourceLabels.run-id)'
```

No `in_progress` run and no cluster: nothing runs in GCP, nothing costs. A run's cluster
is `platform-gh-<run id>-<attempt>`, its context `gke_<project>_<zone>_platform-gh-…`:
check `kubectl config current-context` before assuming `kind-shortly`. No `gcloud` on the
PATH: `source "$(brew --prefix)/share/google-cloud-sdk/path.zsh.inc"`.

## 2. Start and watch

1. Check nothing is `in_progress` (step 1). Then run:
   `gh workflow run gke-e2e.yml --repo easypeasyops/platform --ref main -f apps=true`.
   It only works from `main`: the GCP provider refuses any other ref. `apps` is all or
   nothing. `true` deploys every app in `apps/` (a suspended one is skipped). `false`
   installs and checks the platform alone. A rerun (`gh run rerun <id>`) gets its own
   run ID, `gh-<id>-2`.
2. Find the run (`gh run list … -L 1`) and watch it in the background:
   `gh run watch <id> --repo easypeasyops/platform --exit-status`. Expect 30 to 50
   minutes; the job's limit is 2 hours. Say times in America/Los_Angeles.

## 3. Read a failure

1. The first red step:
   `gh run view <id> --repo easypeasyops/platform --json jobs -q '.jobs[].steps[] | select(.conclusion=="failure") | .name'`.
   The `report` job puts the same on the issue "GKE e2e is red"
   (`gh issue list --repo easypeasyops/platform --search "GKE in:title"`). A green run
   with apps on closes it.
2. Save `gh run view <id> --repo easypeasyops/platform --log-failed` to the scratchpad
   and grep it. By step, as RUNBOOK says:
   - *Create the cluster*: Terraform's error (quota; a lost Spot node: run it again).
   - *Install the platform*: install's report and the *Argo CD state (on failure)* dump
     (sync errors, Jobs, warning events, Job pod logs). Early API timeouts are GKE
     resizing a new control plane.
   - *The apps, as kind's e2e checks them*: the `FAIL:` line and the `--- front door ---`
     block (`connect 0`: nothing answered on that port; a connect with no first byte:
     the app didn't answer).
3. Quote the evidence and say what it can't tell apart. A fix is a PR. Its merge starts
   the next run if it touches the paths above.

## 4. Nothing left in GCP

After every run, check *Drain*, *Destroy the cluster* and *Nothing left in GCP* are green.
If one is red, something may still be up and costing money: give Emrah RUNBOOK's "Clean up
by hand" commands with the run's `RUN_ID` filled in, now. The reaper (`gke-reaper.yml`,
every 3 hours) deletes what is older than 3 hours:

```bash
gh run list --repo easypeasyops/platform --workflow gke-reaper.yml -L 3
gh workflow run gke-reaper.yml --repo easypeasyops/platform -f dry-run=true   # lists, deletes nothing
```

A red reaper means it deleted something: a run's teardown didn't happen. Find that run.

## 5. What it cost

The billing export lags about a day, so ask the day after the run:

```bash
gh workflow run gke-run-cost.yml --repo easypeasyops/platform -f run-id=gh-<run id>-<attempt>
```

Empty `run-id` means the latest run in the export. Read the step "The run's cost" (or the
summary): cost by service, before and after credits, labelled and in-its-hours. "No … in
billing_export yet" means wait a day. If it prints the query's statements but no table,
say so and quote it; don't report a zero cost.

## 6. Seeing a page on GKE

A cluster lives only between install and teardown. During *The apps* step:
`gcloud container clusters get-credentials platform-<RUN_ID> --zone <zone> --dns-endpoint`, then
`kubectl -n argocd port-forward svc/argocd-server 8080:443`, or curl the front door's IP
(`kubectl -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}'`)
with a `Host:` header. Then `kubectl config use-context kind-shortly`.

Report the run (link, commit, LA times), each step's result, the issue, the teardown and
the cost. When the next step is his, end with `wrap_up`, the exact command first.
