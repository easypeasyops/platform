---
name: platform-cloud-run
scope: platform
stage: ship
description: Start, watch and read the GKE and EKS runs (gke-e2e.yml, eks-e2e.yml), confirm each run's teardown and its reaper left nothing in GCP or AWS, and read what a run cost. Use when the owner says "yes, start the GKE run now", "start the EKS run", "run both clouds", "start the second GKE run", "why did it fail", "why did the EKS run fail", "meanwhile, start KEY-143's cost run", "is my cluster running in gce now?", "is anything still up in AWS?" or "how can I see a webpage running inside my gke cluster". KEY is the project's Jira key (atlassian.project in platform.yaml).
---

# The cloud runs

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>`, `<context>` is `cluster.context`.

Both clouds run the same `cloud-run.yml` with a different `provider`. It makes a cluster,
installs the platform with that cloud's profile, runs kind's e2e checks and the drills on
every app namespace (`scripts/cloud-run.sh <provider> check`), then tears down: `drain`,
`terraform destroy`, `leftovers`. Both run Mondays 13:41 UTC on the same commit
(`cloud-runs.yml` then pairs them: `scripts/cloud-pair.sh <sha>`), on a merge to `main`
touching what they test (the workflow's `paths:`), and by hand; one run per cloud at a time.
Both start only from `main` (the cloud refuses another ref's token). A run's ID is
`gh-<run id>-<attempt>`, its cluster `platform-<RUN_ID>`.

| | GKE | EKS |
|---|---|---|
| Workflow | `gke-e2e.yml` | `eks-e2e.yml` (skipped without the variable `AWS_CI_ROLE_ARN`) |
| Terraform, profile, hooks | `infra/gcp/gke`, `deploy/profiles/gke`, `scripts/cloud/gke.sh` | `infra/aws/eks`, `deploy/profiles/eks`, `scripts/cloud/eks.sh` |
| Region | `gcp.region` | `aws.region`, the project's only one |
| Reaper | `gke-reaper.yml`, every 3 h | `eks-reaper.yml`, after each run and every 3 h; a dispatch is a dry run unless `-f dry-run=false` |
| Issue when red | "GKE e2e is red" | "EKS e2e is red" |
| Cost | about 0.25 USD an hour; measured per run by `gke-run-cost.yml` | about 0.35 USD a one-hour run, an on-demand estimate (DESIGN.md); not measured per run |
| RUNBOOK | "The weekly GKE run" | "The weekly EKS run", "The AWS foundation" |

Where the aws-mcp tools are loaded, run the AWS reads below through them; on AWS, also follow
`~/.claude/rules/aws-new-experience.md` (CLAUDE.local.md).

- **The owner's call:** starting a run (only on their yes for that cloud and that run), a
  real reaper run, any hand cleanup in GCP or AWS. If permissions refuse `gh workflow run`,
  give them the command and watch for their run.
- **Yours:** watching, logs, issues, the cost reads, the reapers' dry runs.

## 1. Is a cluster up?

```bash
gh run list --repo <platform> --workflow gke-e2e.yml -L 3
gh run list --repo <platform> --workflow eks-e2e.yml -L 3
gcloud container clusters list --format='table(name,location,status,resourceLabels.run-id)'
aws eks list-clusters --region <aws.region>
```

No `in_progress` run and no cluster: nothing costs. A cluster with no run in progress is a
leftover (section 4), or on EKS a laptop run: it collides with the CI run on the secrets'
names, and the reaper deletes it after 3 hours. Check `kubectl config current-context` before
assuming `<context>`. No `gcloud`:
`source "$(brew --prefix)/share/google-cloud-sdk/path.zsh.inc"`. No AWS credentials: `aws login`.

## 2. Start and watch

1. Nothing `in_progress` and no cluster up for that cloud, then
   `gh workflow run <gke|eks>-e2e.yml --repo <platform> --ref main -f apps=true`.
   `apps=true` deploys every app in `apps/` (suspended ones skipped), `false` the platform
   alone. GKE only: `-f regional=true` is the regional control plane's trial (its fee is
   outside the free tier). "Run both clouds": dispatch both, then the pair shows once the
   second ends.
2. `gh run watch <id> --repo <platform> --exit-status` in the background.
   GKE 30 to 50 minutes, EKS under 45 as its target; the jobs' limits add up to under 3
   hours. The verdict is the job *<GKE|EKS> e2e / Cloud run*, 11 to 16 minutes before the
   run ends (*Teardown* follows):
   `gh run view <id> --repo <platform> --json jobs -q '.jobs[] | "\(.name): \(.conclusion)"'`.

## 3. Read a failure

1. The first red step:
   `gh run view <id> --repo <platform> --json jobs -q '.jobs[].steps[] | select(.conclusion=="failure") | .name'`.
   The `report` job puts it on the cloud's issue
   (`gh issue list --repo <platform> --search "e2e is red in:title"`); a green run with
   apps closes it.
2. Save `--log-failed` to the scratchpad and grep it, by step:
   - *Credentials and tools (eks):* the role refused the token: not from `main`, or
     `AWS_CI_ROLE_ARN` wrong.
   - *Create the cluster:* Terraform's error. GKE: quota, a lost Spot node (run it again).
     EKS: an `AlreadyExists` on a secret is another run's, or a laptop run's, still there.
   - *Install the platform:* install's report and the *Argo CD state (on failure)* dump.
     Early API timeouts on GKE are it resizing a new control plane.
   - *The apps, as kind's e2e checks them:* the `FAIL:` line and the `--- front door ---`
     block (`connect 0`: nothing answered on that port; a connect with no first byte: the
     app didn't answer).
   - A drill (alert, canary, new app, restore, node): the step's last lines name what it
     waited for and didn't see.
3. The same step red on both clouds on one commit points at the platform; red on one cloud
   only, at that cloud's profile, hooks or Terraform. Check the other cloud's run on the
   commit (`scripts/cloud-pair.sh <sha>`) before naming a cause.
4. Quote the evidence and say what it can't tell apart. A fix is a PR; its merge starts
   the next run if it touches the workflow's paths.

## 4. Nothing left in the cloud

After every run, *Drain what Kubernetes made in the cloud*, *Destroy the cluster* and
*Nothing left in the cloud* must be green (the job *Teardown*). That includes a run the
owner asks to stop: `gh run cancel <id>` still runs the teardown (`if: always()`), so watch
it to the end. A cancel during *Create the cluster* kills the apply, which can leave the
state locked and the cluster missing from it (run 48003114109): the cloud's RUNBOOK "Clean
up by hand" then starts with `terraform force-unlock` and deleting the cluster itself.

If one is red, something may still cost money: give the owner that cloud's RUNBOOK "Clean up
by hand" commands with the `RUN_ID` filled in, now. On EKS, *Drain* and *Nothing left in the
cloud* name each leftover by kind and ID (a load balancer, target group or security group
from the Load Balancer Controller, a volume from EBS CSI); one of those blocks deleting the
VPC until it is gone.

A reaper deletes what is older than 3 hours; a red reaper means a run's teardown didn't
happen: find that run.

```bash
gh run list --repo <platform> --workflow <gke|eks>-reaper.yml -L 3
gh workflow run gke-reaper.yml --repo <platform> -f dry-run=true   # lists, deletes nothing
gh workflow run eks-reaper.yml --repo <platform>                   # a dry run by default
```

## 5. What it cost

Billing lags about a day, so ask the day after.

- **GKE:** `gh workflow run gke-run-cost.yml --repo <platform> -f run-id=gh-<run id>-<attempt>`
  (empty: the latest run in the export). Read the step "The run's cost": by service, before
  and after credits. "No … in billing_export yet": wait a day.
- **EKS:** no per-run figure, by the owner's decision: cost allocation tags and a Data
  Export need advanced AWS features, which would remove the project's spend limit. Report
  DESIGN.md's on-demand estimate (about 0.35 USD for a one-hour run, more with a second
  node) scaled by the run's duration, and say it is an estimate. Don't propose turning on
  advanced features to get a measured one.

No figure: say so and quote what came back; never report a zero cost.

## 6. Seeing a page on a run's cluster

- **GKE,** only during *The apps* step:
  `gcloud container clusters get-credentials platform-<RUN_ID> --zone <zone> --dns-endpoint`,
  then `kubectl -n argocd port-forward svc/argocd-server 8080:443`, or curl the front door's
  IP (`kubectl -n gateway get gateway front-door -o jsonpath='{.status.addresses[0].value}'`)
  with a `Host:` header. Afterwards `kubectl config use-context <context>`.
- **EKS:** not from the laptop. The cluster's only access entries are the CI role's and
  whoever applied it (`infra/aws/eks/main.tf`), and the front door admits only the runner's
  address (*The runner's address*). Say so; adding an access entry to a run's cluster is the
  owner's call, and a change for every run is a ticket.

Report the run (link, commit, cloud, times), each step's result, the issue, the teardown and
the cost; with both clouds on one commit, the pair. When the next step is theirs, end with
`wrap_up`, the exact command first.
