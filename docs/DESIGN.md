# Platform design

What this repo owns, how its parts fit and why they are shaped this way. How to operate
them is in [RUNBOOK.md](RUNBOOK.md); how to change them is in [CLAUDE.md](../CLAUDE.md).

The platform's parts were designed inside the first app, shortly, and described in its
design doc (links' `apps/shortly/docs/DESIGN.md`). They moved here with platform plan
Phase 3; this is their description, as they are on `main`. An app's own design (its
requests, data, SLOs, capacity, the end-to-end drills its CI runs) stays in the app's repo,
and so do the measurements and incidents behind the choices below, in links' doc.

## Overview

An app team changes its code, its values and the release each environment runs. Everything
else is the platform's: how the app is checked and built, the chart that turns its values
into Kubernetes objects, what the cluster admits, and what runs beside it.

```mermaid
flowchart LR
  subgraph app["App repo (hotel_social_posts, links)"]
    code[Code and Dockerfile]
    vals["Values and SLO spec<br/>deploy/service, deploy/envs"]
    rel["release.yml<br/>tag app/vX.Y.Z: image and provenance"]
  end
  subgraph plat["This repo"]
    wf[Reusable workflows]
    chart["Service chart<br/>signed OCI release"]
    envs["apps/app/envs/env.yaml<br/>chart digest, values files"]
    pc["Platform chart<br/>app-of-apps"]
    pol[Admission policies]
    sec[Secret store]
  end
  subgraph cluster["Cluster (kind)"]
    argo[Argo CD]
    ns["Namespace app-env"]
    kyv[Kyverno]
  end
  code -->|CI calls| wf
  envs --> argo
  chart --> argo
  vals --> argo
  argo -->|renders, syncs| ns
  pc --> argo
  pol --> kyv
  rel -.->|"digest in the app's env values"| vals
  kyv -->|admits or refuses pods| ns
  sec -.->|External Secrets| ns
```

| Part | Where | An app uses it by |
| --- | --- | --- |
| Reusable workflows | `.github/workflows/reusable-*.yml` | Calling them from its CI, pinned by this repo's commit SHA |
| Service chart | `charts/service/` | Its values files; the chart's digest is pinned here, in `apps/<app>/envs/<env>.yaml` |
| The app's environments | `apps/` | A folder, reviewed here |
| Platform chart | `deploy/argocd/platform/` | Nothing to do: it is what the cluster runs beside the app |
| Admission policies and the deploy gate | `deploy/policies/`, `scripts/verify-image.sh` | Releasing from its own `release.yml` at an `<app>/vX.Y.Z` tag |
| Secret store | `deploy/secrets/` | `secretEnv` and `database.cluster` in its values |

**The repo is an API.** Apps pin this repo's commits (workflows; links' `platform.lock`)
and the chart's digests, so a change reaches an app only when its pin moves, in a PR whose
CI proves the app on it. A change an app must react to goes expand, migrate, contract,
never in one PR; CI refuses a PR that removes a reusable workflow's input, or makes one
required, while an app's `ci.yml` hasn't migrated (`scripts/check-workflow-inputs.py`).
`main` is never rewritten and a published chart version is never replaced.
What does not wait for a pin is the cluster itself: Argo CD syncs the platform chart, the
policies and `apps/` from `main` within a minute of a merge.

## Reusable workflows

`workflow_call` workflows hold the checks every app's CI runs, so a fix to a check is made
once: one check per language, and one image workflow for every language (the app contract is
the image's behaviour, not its language). This repo's own tests run through the Python check,
so it is exercised on every PR here; the Java and Rust checks are exercised by
app-template's `java-template` and `rust-template`.

| Workflow | Does | Inputs |
| --- | --- | --- |
| `reusable-python-check.yml` | `uv sync --locked` (fails on a stale lock), ruff format and lint, mypy, pytest with a coverage floor | `working-directory` (an app in a domain repo: `apps/<app>`), `coverage-min` (90), `typecheck-paths`, `helm-version`, `fetch-depth` |
| `reusable-java-check.yml` | `./mvnw verify` on a pinned Temurin JDK, Maven dependencies cached. The project's build defines the checks (formatting, compile, tests) and enforces the coverage floor it is passed as `-Dcoverage.min` | `working-directory`, `java-version` (21), `coverage-min` (0.90) |
| `reusable-rust-check.yml` | `cargo fmt --check`, `cargo clippy -D warnings`, the tests through `cargo llvm-cov` with a line-coverage floor, all `--locked` (fails on a stale `Cargo.lock`). The toolchain is the project's `rust-toolchain.toml`, so CI and the Dockerfile build with the same compiler; `target/` cached | `working-directory`, `coverage-min` (90), `coverage-ignore` (`src/main\.rs$`: the entry point is the smoke test's) |
| `reusable-image.yml` | Builds the image, scans it with Trivy (HIGH and CRITICAL with a fix available: failing on unfixable ones trains people to ignore the scanner), runs the app's smoke test against it | `context`, `smoke-command` (the image's tag is in `$IMAGE`) |
| `reusable-kind-e2e.yml` | One app in one environment on the platform its repo pins (`scripts/kind-e2e.sh`): kind with the platform at the caller's `platform.lock` commit (`cluster.sh up`, no backups), the image built from the app's repo, its namespace as the `apps` ApplicationSet makes it, placeholders for the keys its pods read, the chart at the caller's pin with the values files `apps/<app>/envs/<env>.yaml` lists (a database's backups off: there is no bucket). Checks every workload Ready, the front door on each hostname, every metrics target up and the PrometheusRules loaded. About 15 minutes: an app runs it on lock and chart pin PRs, not every PR. A caller that isn't the app (the platform's own CI) names the app's repo and commit, the platform commit and, for an app the platform doesn't deploy, its values files | `app`, `env`, `context`, `chart`; optional `platform-ref`, `app-repository`, `app-ref`, `values-files` |
| `reusable-sbom-diff.yml` | On a PR that moves an env file's `image.digest`: what changed between the two releases' bills of materials (`scripts/sbom-diff.py`, PT-261), as one comment replaced on each push. It also checks the packages a release adds or changes for a critical CVE with a fix (Trivy) or a licence off `scripts/sbom-policy.yaml`'s allowlist (PT-307); `fail-on` says whether they fail the job. servicemonitor's deploy PRs here call it (`sbom-diff.yml`) | `files` (the env files, one per line), `repository` (the image, when the env files don't name it), `platform-ref`, `fail-on` (`findings`, the default: fails; `nothing`: a report) |
| `reusable-dependency-auto-merge.yml` | On an app repo's Dependabot PR: turns on squash auto-merge when every change is low risk (below), and says in one comment why it merges itself or what makes it wait (`scripts/low-risk-update.py`, PT-422) | none |

Each check takes `run`: with `run: false` the job reports success without doing the work. A
docs-only PR then passes its required checks in seconds; a workflow-level paths filter
would leave them pending forever. The caller decides what counts as docs-only.

**Not here: the release workflow.** A reusable workflow becomes the signer named in the
provenance it attests, and the admission policy and the deploy gate identify a release by
its signer: the app repo's own `release.yml`. So each app repo keeps its release workflow.

Actions are pinned by commit SHA, tokens are least-privilege (`permissions`,
`persist-credentials: false`), and Renovate keeps the pins fresh (`renovate.json5`, PT-383;
Dependabot is off, its config kept until Renovate has opened a PR of each kind). A release is
at least a week old before its PR opens, so a compromised release is likely pulled before it
can merge on a green `ci` (PT-190); the apps' own service chart pins don't wait. GitHub's
security alerts are off on this repo, so neither bot opens security PRs. An action,
Python package or base image whose release date nothing gives (the uv image) is held on the
Dependency Dashboard until someone ticks it.

What auto-merges on a green `ci`: minor and patch updates of actions and Python packages, and
base image digests, when their lockfiles only change versions; and the staging and ops chart
pins. What waits for Emrah: a major update (a tick on the Dependency Dashboard opens its PR),
one that adds a package to a lockfile (a transitive one included), an action's digest that
moves under the same version, a base image's new tag, the upstream bumps and every prod pin.
On every PR of Renovate's, `scripts/dependency-diff.py` comments the packages it adds, removes
and changes in each `uv.lock` and `.terraform.lock.hcl` (PT-211).

Renovate merges only the chart pins itself. A merge by its token starts the workflows a push
to main starts, and an action bump in a cloud run's workflow would start a paid run with
nobody watching. So `dependabot-auto-merge.yml` merges the rest with `GITHUB_TOKEN`, whose
merge starts none, and knows them by their branch, which only `renovate.json5` names.

In an app repo, Dependabot opens the PRs and `reusable-dependency-auto-merge.yml` (PT-422)
decides, from the files the PR changes. What auto-merges on a green `ci`: a base image's new
digest under the same tag, a patch update of a package or an action, and, in a `uv.lock`, a
minor update of a package only the dev groups need. What waits for a person: every other
minor, which is stricter than here because these are the packages the app runs on, a major, a
new tag, a package new to a lockfile or to what the app runs on, one from another source, a
version it can't compare (a pre-release), all of Maven's and any `Cargo.toml` change, and a PR
with a commit that isn't Dependabot's. Dependabot's `cooldown` holds a release for a week. A
lock can hold a newer release than the one Dependabot looked up, so the workflow also checks
the upload times in a `uv.lock`; `Cargo.lock` has none, so crates rely on the cooldown alone.
Renovate still merges the app repos' `platform.lock` and chart PRs itself.

## The service chart

One Helm chart, `charts/service`, deploys every app. The app's values say what is specific
to it (its name, image, env list, hostnames); the chart's defaults are production-shaped.

| Value | Renders |
| --- | --- |
| (always) | Deployment (`maxUnavailable: 0`, `maxSurge: 1`), Service, startup, liveness (`/healthz`) and readiness (`/readyz`) probes, a `preStop` sleep before SIGTERM, topology spread. Pods run as UID 10001, non-root, read-only root filesystem, no capabilities, seccomp `RuntimeDefault`, no ServiceAccount token |
| `autoscaling`, `podDisruptionBudget` | An HPA on CPU (and no `replicas` on the workload, which would reset the live count at every sync); a PDB when the minimum replica count is above 1. Rendering fails if `maxReplicas × config.dbPoolSize` exceeds `autoscaling.maxDbConnections` |
| `networkPolicy` | Ingress to the app port from `httpFrom`, to the metrics port from Prometheus only; egress to DNS, the database, the platform's trace collector when `otel.endpoint` is set (`otelTo`, PT-174) and `extraEgress`, nothing else |
| `gateway` | An HTTPRoute attaching the release to the platform's Gateway by hostname |
| `canary` | An Argo Rollout in place of the Deployment (below) |
| `monitoring` | A ServiceMonitor, with a limit on the series one pod may expose (`sampleLimit`, below); from the one `clusterWide` release per cluster (prod), the app's PrometheusRules and dashboards, the platform's SLO dashboard among them |
| `migrations` | A Job running the app's migration command before new pods start; a failure stops the release. Its pod gets the app pod's `imagePullSecrets`, `nodeSelector`, `tolerations` and writable `/tmp` (PT-327) |
| `database.cluster` | The app's own Postgres on CloudNativePG: a `Cluster` `<release>-db`, WAL archived continuously and a base backup hourly to the platform's bucket, network rules both ways. The app reads its URL from the Secret `<release>-db-app`. Argo CD never prunes or deletes the Cluster or what keeps it archiving and reachable (PT-326): turned off, it stays until removed by hand (RUNBOOK); only its base-backup schedule goes |
| `cronJobs`, `workers` | A CronJob or a Deployment per entry from the release image, with the app's env, pull secrets, node selector, tolerations and writable `/tmp`; labelled apart, so the HPA and the PDB don't count them; a network policy of their own |
| `redis` | A single Redis 8 with an append-only file, reachable only from the chart's own pods; no password: the network policy is the boundary |
| `secretEnv` | An ExternalSecret copying the app's keys from its store into `<release>-env` |
| `rbac.clusterRead` | A ServiceAccount the app's pods run as, with its token, and a ClusterRole and ClusterRoleBinding `<namespace>-cluster-read`: `get`, `list`, `watch` on ServiceMonitors, PodMonitors, Probes, PrometheusRules, namespaces and NetworkPolicies, nothing else. With it, the app's NetworkPolicy allows egress to the API server: `networkPolicy.apiServerTo` (default: the private ranges) on TCP `networkPolicy.apiServerPort` (6443). Only for an app on the platform's list (below) |

**Cluster-wide read access is the platform's to give.** `rbac.clusterRead` is a value in the
app's repo, which changes without a PR here, so nothing in this repo's CI can be what stops
an app from setting it. The app's AppProject is: Argo CD applies a cluster-scoped object
only if `apps/<app>/project.yaml` lists it by name, and fails the whole sync otherwise, so
an app that sets the value without being allowed keeps running what it ran. The list of
apps that may is `CLUSTER_READ_APPS` in `scripts/check-apps.py`; `tests/test_cluster_read.py`
holds every project to it (no cluster-scoped kind beside its namespaces unless the app is
listed, then exactly those two objects per namespace), and check-apps reports an app that
sets the value off the list, or without its project's entry, where its values are next
rendered in CI. An admission policy would enforce the same list a second time; the project
already does, with no new moving part.

**The way to the API server is by address.** With `rbac.clusterRead` the chart adds the
egress rule itself, so an app's values never carry a cluster's addresses. The API server is
a host-network endpoint (on kind the control-plane node, port 6443, behind the `kubernetes`
Service's 10.96.0.1:443), so no pod or namespace selector matches it; only an `ipBlock`
does. And the rule names 6443, not 443: kindnet's policy engine (kube-network-policies)
judges a pod's connection to the node in the `input` hook, after kube-proxy's DNAT, so what
it sees is the node's address and port (`nft list table inet kindnet-network-policies` on
the node; Kubernetes leaves before-or-after-rewrite to the implementation). The node's
address is Docker's to assign and differs per laptop, so the default is the three private
ranges: it closes the internet and every other port, and admits any private address on
6443 (a pod listening there, if its own policy lets the app in). No other policy in the
platform restricts egress, so there was no rule to copy. Narrower, for kind, would be
Docker's address pools (`172.16.0.0/12`, `192.168.0.0/16`), which leave out the pod and
Service ranges; that needs a value the platform sets for every app (the ApplicationSet),
which it doesn't do yet. Another cluster's engine may see another address and port
(Cluster contract, [network policy](#c-netpol)).

**The env list is the app's.** The chart renders `env` as it is, in order: which variables
an app reads is not the chart's business. Each entry is a template, so it can read
`config.*`, which an environment's file overrides.

**Order under Argo CD.** Sync waves put the secret env and the database first (the
database held until its Cluster is healthy), then the migration, then the app.

**Its behaviour is its golden renders.** `tests/<app>/<env>.golden.yaml` holds what the
chart renders for each fixture (shortly, and minimal apps for each optional part). CI
diffs them, so a refactor must leave them byte for byte the same, and an intended change
shows as the manifests Argo CD will apply, not as template edits.

**Releases.** A `service/vX.Y.Z` tag publishes the chart to
`oci://ghcr.io/easypeasyops/charts/service` with Sigstore provenance, and the GitHub
Release's notes hold its digest (README, Releasing the service chart). Semantic versioning
since 1.0.0: a change an app must react to is a major version (`CHANGELOG.md`, which CI's
`chart changelog` job requires a line in for every template or values change). Apps are
pinned by digest, one environment per PR, staging first; `scripts/check-apps.py` verifies in
CI that each pinned digest is a release whose provenance verifies and that the chart
renders with the app's values fetched from its repo (a tool's values, in this repo, from the
PR's own checkout, PT-325). Staging first is checked, not only
followed: `scripts/check-prod-follows-staging.py` refuses a prod pin to a chart digest that
staging has not had on main, so staging and prod can't move in one PR (PT-175). Being on main
isn't having run: a chart new to prod also needs staging's Application to have been Synced
and Healthy on it, which a CronJob in the cluster (`staging-status`) posts as a commit status
on staging's pin commit, since CI can't reach the cluster. A digest prod ran before
needs no status, so a rollback is never held up (PT-189), unless prod was rolled back from it:
`apps/<app>/retired-digests.yaml` lists those, and a prod pin to one is refused until the
same PR removes it from the list (PT-314). The app's image digest is checked
the same way in its own repo (links' `test_prod_runs_only_what_staging_ran`).

**Who posts staging's status.** Anyone who can write statuses on the repo could post
`deploy/<app>-staging: success`, so the check counts only its poster's (the status's
`creator`, PT-290): a GitHub App with one permission, Commit statuses: write, installed on
this repo only, named by `stagingStatus` in `platform.yaml` (its slug, App ID and
installation ID). Its private key is in the cluster's secret store (and, for the laptop
cluster's rebuilds, the laptop's Keychain, `<prefix>-staging-status-key.*`); an hour's
installation token scoped to statuses on this repo is made from it, and no person's login
posts. It runs in the cluster, not in a GitHub-hosted workflow, because a hosted runner can't
reach `kind-shortly`; a sleeping laptop still holds prod pins (out of scope). The check
accepts the App alone: the owner's `gh` login, which posted until the App's status was proven
on a real prod pin (#904), no longer counts.

A launchd job on the laptop posted it at first; a cluster without a Mac couldn't run that, so
the work moved into the cluster (PT-353): the CronJob `staging-status`
(`deploy/platform/staging-status/`), on where `cluster.sh` finds the App's key in the store
(`components.stagingStatus`). On kind, `create` puts it there from Keychain when the store has
none, and where there is none at all `up` says the poster is off (PT-402). External Secrets holds the App's key and trades it for the hour's
token (its `GithubAccessToken` generator); the pod gets the token, never the key, may list
Applications and nothing else, and reaches only DNS, the API server and GitHub's API. Not
Argo CD's notifications controller: it posts on a commit an Application names, and a staging
Application names its chart's digest, its app repo's commit and this repo's newest one, not the
older commit that pinned the digest, which is the one the check reads. It would also run all
the time on a node with no memory to spare, where a CronJob's pod runs for seconds.

**SLO rules.** `scripts/gen_slo_rules.py` turns an app's SLO spec into recording rules and
multi-window burn-rate alerts (each needing a minimum of bad events, so a quiet hour can't
page on one slow request), as a values file the chart ships. A generator because the rules
are too repetitive to write by hand, and small enough to need no extra binary or CRD. Its
output's bytes are in every app's goldens, so its dependencies are pinned in the script.
The window is 30 days (the generator accepts no other: the burn-rate factors assume it),
and Prometheus keeps 30 days to match (PT-393). A rule can still only look back as far as
the data goes: less than 30 days until 2027-01-17 (the retention was 10 days before), and
again once `retentionSize` or a fresh volume cuts it (RUNBOOK, Prometheus data). Then
`slo:sli_error:ratio_rate30d`, and the "Error budget remaining" built on it, is the error
ratio of the days Prometheus has, not of 30: an incident older than that has left the
budget, which shows it restored. The burn-rate alerts are unaffected (their longest window
is 3 days). The retention was 10 days while 30 were 17 to 39 GB on the laptop (PT-27);
after the unused API server histograms were dropped (PT-37) 30 days are about 4 GB, 7 GB
if the laptop never sleeps. The dashboard still says what it shows: "Budget looks back" is
the days of data there are, beside the budgets.

On low traffic the budget is a ratio of a handful of requests. Nothing guards it the way
the alerts' minimum of bad events guards them: aipostit's prod had 25 valid requests in
the window and 4 slow ones, and with a 0.99 objective allowing 0.25 of a request, its
latency budget read -1501% while no alert fired (PT-62). The budget stays as it is (it is
right, and servicemonitor reads it), but the rules also record the window's valid events,
`slo:sli_events:increase30d`, and "Requests in the budget" shows them beside it with the
bad ones (`slo:sli_error:ratio_rate30d` times that). So a budget far below 0 reads as how
many requests it really is (PT-70).

The rules are one set per app, for all its environments: they aggregate `by (namespace)`,
and only the one `clusterWide` release (prod, or a tool's single environment) ships them, so
staging and prod get separate budgets and burn alerts from one copy of the rules (PT-61,
Emrah, 2026-11-16). Two copies would record every series twice. Alertmanager routes each
environment's alerts by `namespace`: staging's go to its own channel and never notify anyone
(deploy/kind/monitoring-values.yaml). So an environment without an SLO series has had no
requests in the window; it doesn't mean it has no rules.

Every Prometheus reads every app's series, so each selector in an app's rules, its alerts'
and its SLO spec's alike, limits itself to the app's own namespaces with a `namespace`
matcher: `namespace=~"<app>-.*"`, which keeps staging's and prod's alerts from the one copy.
A `job` or object-name matcher isn't enough: another namespace can have the same. Without
it, every app exports `http_requests_total` and every database the CloudNativePG metrics, and
one app's rule fires for the others' namespaces under its own name and route: shortly's
backup alert fired for dbcanary-ops (PT-335). The platform's cluster-wide series
(`platform:*`, the sleep signal) are the exception. `scripts/check-apps.py` (step 9) fails on
a selector without such a matcher (PT-336). The SLO
rules' reads of their own recorded series (`slo:*{slo="..."}`, in the burn alerts and the
budget) come from `scripts/gen_slo_rules.py`: it copies the SLI selector's `namespace`
matcher (`=` or `=~`) onto them, so two apps whose SLOs share a name don't read each other's
series. A selector without one leaves them unscoped, and step 9 fails on both.

One Prometheus for every app also means one app could fill it. So each app's scrape has a
limit (`monitoring.sampleLimit`, PT-379), 3000 series a pod: over it Prometheus refuses that
pod's scrape, and only that app goes blind, with a ticket in its channel (RUNBOOK, App scrape
alerts). 3000 is three times the largest app (servicemonitor, 918 at its peak), and an app at
its most pods with every one at the limit (nine: 4 stable, 4 canary, 1 staging) still fits in
the memory Prometheus has to spare. The databases' PodMonitors have no limit: their
metrics are the operator's, not the app's.

### Canary releases

Probes and a rolling update only stop a release whose pods never become ready. A release
that starts, passes its probes and then fails requests needs a canary: with
`canary.enabled` the Rollout gives the new version each of `weights` (10%, then 50%) of
the Gateway's traffic in turn, and moves on only if analysis passes.

- **Traffic split:** the HTTPRoute has two backends, the stable and canary Services; Argo
  Rollouts sets their weights through its Gateway API plugin, so the split is per request,
  whatever the pod count. Stable pods stay up during the steps: an abort is the weight
  going back to 0.
- **Analysis** runs on the canary's pods only (Prometheus labels each pod's series with
  its pod-template hash), over a 1-minute rate: `traffic` (too little proves nothing, so
  it fails rather than passes), `error-ratio` (5xx share, one bad measurement aborts) and
  the app's `latencyChecks` (p99 per route, coarse on purpose). Thresholds are absolute: a
  comparison against stable needs enough traffic on both sides.
- **Synthetic traffic:** a k6 Job runs beside each analysis step, through the Gateway, with
  the app's script. Part of the analysis, so every canary gets it, whoever started it. A
  prod with real users turns it off.
- **Prometheus may restart meanwhile.** A query without an answer is retried for as long as
  the checks themselves take (`count` x `interval`, 120 s), and the k6 Job runs that much
  longer, so a step takes 280 s. Away for longer, and the canary aborts, unjudged (PT-414).
- **No monitoring, no analysis.** Without the ServiceMonitor kind in Helm's API list, the
  chart renders plain pauses (`canary.pauseWithoutAnalysis`), so it installs on a cluster
  without Prometheus. Under Argo CD that list is the application controller's, which can
  miss a CRD that arrived in a burst (gitops-engine re-lists without adding it): on a fresh
  cluster shortly's prod canary ran on pauses (links' kind e2e). `cluster.sh up` restarts
  the controller once every CRD is in, hard-refreshes the apps' Applications, and fails if
  a canary that asks for analysis has none (`scripts/check-canary-analysis.py`; RUNBOOK, A
  canary with no analysis). links' e2e restarts the controller itself before its step 12
  (easypeasyops/links#183): it can drop that once its `platform.lock` is past this.
- **Rollbacks skip the steps** (`rollbackWindow`), and so does a first install.
- **Argo CD and Argo Rollouts share the objects.** The ApplicationSet's template ignores
  the route's weights and the Services' hash selector, or self-heal would undo a canary
  mid-flight. A sync during a canary still re-applies the route, so its weights go back to
  100/0 until Rollouts sets them again: keeping them (`RespectIgnoreDifferences`) froze the
  route's backends, and turning canary on never reached it (PT-233).
- Not covered: a problem that shows only at full load or after a long time, and
  migrations, which run before any canary pod and must stay backward compatible.

## Apps under Argo CD

`apps/applicationset.yaml` generates one Application, `<app>-<env>`, per
`apps/<app>/envs/<env>.yaml`. The env file pins the service chart by digest and lists the
values files to layer from the app's repo. So onboarding an app is a folder here, and every
app gets the same template.

- **The platform owns how, the app owns what.** The chart and its pin are here; the values
  and the image digest are in the app's repo, read from its `main`. Promoting a release is
  a PR there; moving a chart version is a PR here.
- **The namespace comes with the Application.** Argo CD creates `<app>-<env>` with the
  restricted Pod Security Standard enforced, the labels `easypeasyops.github.io/app` and
  `/env`, and its baseline, `deploy/app-namespace/` (default-deny ingress).
- **Everything that serves every app selects namespaces by that label:** the admission
  policies, the Gateway's app listener, the bucket's store, each app's own store. A new app
  needs no edit there. A label added to the template reaches an existing namespace only at
  its Application's next sync, and doesn't trigger one: sync, and check
  `kubectl get ns -l <label>`, before anything selects by it (platform #61 didn't, and
  shortly's front door was down for 3 minutes).
- **Least privilege per app.** `apps/<app>/project.yaml` is the app's AppProject: the
  service chart, its repo and this one as sources; its namespaces as destinations; and no
  cluster-scoped kind except those namespaces, by name (and, for an app on the cluster-read
  list, the two objects of `rbac.clusterRead`: The service chart, above).
- **Auto-sync, prune and self-heal:** git is the only way in, a hand edit is reverted,
  and a revert of the PR is the rollback. The ApplicationSet leaves `syncPolicy` alone once
  an Application exists, so break glass (auto-sync off on one Application) still works.
- **Deleting never deletes the app:** no finalizers, and `preserveResourcesOnDeletion`.

Pull, not push: the cluster needs no credentials in CI, and drift is corrected, not just
avoided. Argo CD polls GitHub (a laptop can't receive a webhook), so a merge lands within
about a minute.

### Tools in this repo

A tool the platform itself ships (servicemonitor, PT-51) is an app like any other, without
a repo of its own: `tools/<app>/` holds what an app keeps in its domain repo's
`apps/<app>/` (`app/`, `tests/`, `Dockerfile`, `pyproject.toml` and `uv.lock`,
`deploy/service/values.yaml`, `deploy/envs/<env>.yaml`), and its image is
`ghcr.io/easypeasyops/platform/<app>`. It still goes through the whole contract: its own
checks in CI, a released service chart pinned by digest in `apps/<app>/envs/`, and the
admission policies.

- **Not under `apps/<app>/`.** Argo CD's git file generator globs greedily (`*` crosses
  `/`), so `apps/servicemonitor/deploy/envs/ops.yaml` would match the ApplicationSet's
  `apps/*/envs/*.yaml`, be read as an env file, and fail the generator for every app
  (`tests/test_namespaces.py` keeps the pattern's matches to the env files).
- **Its checks are its own.** The platform's ruff run excludes `tools/`; CI runs each
  tool's lint, types and tests in its folder with its lock and its coverage floor, builds,
  scans and smoke-tests its image, checks its SLO rules against this commit's generator and
  renders its values with the released chart. On a pull request these run only when
  `tools/`, a workflow they use or the generator changed.
- **No `platform.lock`.** The tool and the platform are one commit: the workflows are
  called locally, and a platform change that breaks the tool fails the same PR.
- **Released from this repo.** `release.yml` builds, scans, pushes and attests the image
  from an `<app>/vX.Y.Z` tag on a commit of `main` whose `tools/<app>/pyproject.toml` has
  that version, then runs `scripts/verify-image.sh` on the digest. The admission policy
  needs no entry for it: it accepts `ghcr.io/easypeasyops/<repo>/<app>` signed by
  `<repo>`'s `release.yml` at `<app>`'s tag, and `platform` is one more repo. The chart
  keeps `release-chart.yml` and its `service/v*` tags, which `release.yml` leaves out
  (`tests/test_release_workflows.py`).

`tools/deploybot/` (PT-417) is the Slack bot behind `/shortly`, which starts links' release
workflows (its `docs/ARCHITECTURE.md`).

`tools/dbcanary/` (PT-106) is a tool with no code: only its `deploy/` values. It is a
database the platform owns, so backups are proven without waiting for an app to need one.
Its writer runs `psql` from the database's own image, which the image allowlist admits
in every app namespace.

### What names the platform's owners

`platform.yaml` at the repo root holds the values that name whoever runs the platform, so an
adopter changes one file (epic PT-273); PLAT's how-to
[Adopt the platform](https://consultingcem.atlassian.net/wiki/spaces/PLAT/pages/9338881) walks
through it and the steps no file can do (PT-280). For now those values are the `atlassian:` block (PT-274):
site, cloudId, project, board, space and spaceId; and `owner:` (PT-277), the one engineer
who approves what skills, hooks, scripts and the on-call agent can't do alone: `name`, `github` and
`jiraAccountId`. Skills, agents and the on-call brief say "the owner"; every skill that does
loads the file. Skills get it as they load, from a
`!`-command in `SKILL.md` that `cat`s the file: Claude Code runs it before the model sees the
skill, also through the Skill tool, but only when the command needs no permission prompt
(a pipe or `sed` is handed to the model to run instead). Scripts and workflows read the file
(`scripts/oncall-check.py`, `scripts/new-app.py`, `wiki-drift.yml` with `yq`); the
`guard.py` hook, on bare `python3`, reads `owner.name` with a regex. `tests/test_platform_config.py`
fails when another tracked file holds the cloudId or the spaceId, or the site outside a link to one page,
or when a skill, agent, hook or script names the owner literally.

The `github:` block (PT-279) names the org and this repo. Scripts read it (`new-app.py`,
`check-apps.py`; `wiki-drift.py` gets `--org` from its workflow, and the
watchdog receiver, copied out of the checkout, `--repo` from its installer). Shell scripts use
`scripts/lib/platform-config.sh`, which reads the file without yq: yq is optional on the
laptop, and `verify-image.sh`, the deploy gate, must not need it. The on-call agent gets the
repo from its check: `{platform}` in `allowed-tools.txt`, a line of its brief, and
`ONCALL_PLATFORM_REPO` for its guard hook. The same test fails when a script names the org as a GitHub owner: `github.com/<org>`,
`ghcr.io/<org>`, `<org>/<repo>`. The label domain `<org>.github.io` (PT-275) and local names
such as Keychain items and launchd labels (PT-278) are not GitHub's and are left to their
tickets. A workflow that runs here uses GitHub's own `github.repository_owner` or
`github.repository`, which name the same org by definition. The reusable workflows run in the
app's repo, where there is no `platform.yaml`: they read `<org>/<repo>@<sha>` from its
`platform.lock` and check out the repository it names, so any org's platform works and apps'
lock lines stay as they are. The org is lowercase: it names `ghcr.io` images, which must be.
Renovate can't read the file; the test checks its copy of the org instead. Skills write
`<org>` and `<platform>` (`github.org`, and it with `github.repo`), filled from the
`platform.yaml` their `!`-command injects; agents, which have no injection, say "this
platform repo". The skills that go through the app repos find them at run time as the org's
repos holding a `platform.lock`, never from a list.

`prefix:` (PT-278) names what the platform leaves on the Mac: Keychain services
`<prefix>-*`, launchd labels `com.<prefix>.*`, `~/.local/state/<prefix>*`,
`~/.local/share/<prefix>`, `~/Library/Logs/<prefix>`, and the Slack bot `@<prefix>-alerts`.
`scripts/lib/platform.sh` reads it for the shell libraries and installers; each Python script
reads the file itself (`oncall-drill.py` and the watchdog receiver with a regex: they have no
PyYAML). The receiver runs from a copy away from the checkout, so its plist passes the prefix
in `PLATFORM_PREFIX`. The Slack manifest holds `__PREFIX__`, which `setup-slack-app.sh` fills
in. Keeping `easypeasyops` kept this Mac's names, so nothing moved. `slack.invite`, the
platform's list of Slack members for every app's alert channels (PT-270), lives in the same
file. The test fails when a script, workflow or manifest writes out a local name.

The `aws:` and `gcp:` blocks hold each cloud's one region (PT-276): the foundations and
`infra/aws/eks` take it as `TF_VAR_region` and, for an S3 backend, `-backend-config=region`;
the cloud workflows read it with `yq`, and `scripts/cloud/eks.sh` with `awk`. The test fails
when a file under `infra/` or `.github/` names a region, but for module tests' fixtures.

The cluster gets the org through the platform chart's `org` value (PT-275). The admission
policies take it at render time: `deploy/policies` is a chart whose one template renders each
policy file there with `{{ .Values.org }}` filled in, so the files keep their paths, and the
`kyverno-policies` Application passes `org` (and `restoreDrill`, for the backups). The org
can't come from a ConfigMap at admission: in `require-release-provenance` it sits in the
image glob and the keyless signer's `subjectRegExp`, which Kyverno doesn't evaluate as CEL,
and widening the signer to any org would leave the owner check to CEL alone.

`cluster.sh` reads the org and repo from `platform.yaml` and passes `org` and `repoURL` to
the platform root as Helm parameters, beside `revision`; it also sets the root Application's
own `repoURL` (the root chart's value) and the bootstrap's source. Every git-backed child
pulls from `repoURL`, and the apps' ApplicationSet swaps its copy of this repo's URL and the
service chart's registry (`oci://ghcr.io/<org>/charts/service`) for the chart's. What Argo
CD applies before the root renders anything (`platform-bootstrap.yaml`, `apps-root.yaml` and
the two AppProjects) is a copy: `test_platform_config.py` checks it names `platform.yaml`'s
repo. The charts have no `org` or `repoURL` of their own (PT-281): a render without them
fails, naming `platform.yaml` and `cluster.sh`, rather than fall back to ours.
The alert rules, their promtool tests and the dashboards link `docs/RUNBOOK.md#<heading>`
relative to this repo; the chart's `platform.file` makes each link absolute on `repoURL`'s
`main`, so the on-call opens the adopter's RUNBOOK. `test_platform_config.py` fails when a
file under `deploy/` names the org as a GitHub owner, but for the copies it lists, and shows
the chart rendered for another org naming ours only in the label domain. One copy is data an
adopter replaces: the provenance canary's image (`deploy/kind/provenance-canary.yaml`), a
release of one of the apps, which must be of `platform.yaml`'s org or the policy wouldn't
check it and the canary would pass while testing nothing; the test says so. Where the
chart doesn't render the ApplicationSet (`components.apps` off, the laptop), the apps root
applies `apps/applicationset.yaml` as it is, and each `apps/<app>/project.yaml` allows only
our registry: app data that `new-app.py` writes, outside this ticket.

Renders and tests can't show a name that only breaks a live cluster, so `adopter-e2e.yml`
(PT-297) adopts the checkout as a made-up org with `scripts/adopt-as.sh` and, weekly, brings
the platform up from it on kind. GitHub has no such repo, so the runner serves it and the
cluster's DNS sends `github.com` there: no second org to keep, and a URL still naming ours
fails the start-up instead of quietly reading our repo (RUNBOOK, Adopter e2e).

## The platform chart

`deploy/argocd/platform/` is a Helm chart whose templates are Argo CD Applications
(app-of-apps), one per platform component. `scripts/cluster.sh up` bootstraps Argo CD with
Helm on a fresh cluster, applies the platform's bootstrap and the apps root, and waits;
nothing else is put in the cluster by hand. From then on Argo CD manages its own install too
(the `argocd` child), and the root itself: `platform-bootstrap` renders the root Application
`platform` from `deploy/argocd/root/`, with the values git can't know (the node's
architecture, the revision, the components, a profile, the create step's outputs) set by
`cluster.sh` (PT-188). A change to the root lands on merge, and the bootstrap never prunes
the root, which would take every child with it. It manages itself too (PT-352): the root
chart renders `deploy/argocd/platform-bootstrap.yaml` beside the root, so a change to that
file lands on merge (a field removed from it, at the next `up`: `cluster.sh` still owns it).

- **What is git's, what is the cluster's.** The rendered bootstrap leaves out
  `targetRevision` and `valuesObject`, which `cluster.sh` writes. Server-side apply leaves a
  field it isn't sent as it is, so git can't undo them, nor a revision the upgrade drill
  moves. They stay in the live Application, not an object of their own: Argo CD renders Helm
  with no access to the cluster, so a chart couldn't read one. Parameters every cluster gets
  (`org`, `repoURL`, the chart's `fixedParameters`) are git's: they win over `cluster.sh`'s
  copies, which an install's first render needs.
- **A bad change.** One that doesn't render, or that the API server refuses, applies nothing
  to the bootstrap: the last good spec keeps running and the next good commit lands. A valid
  one that stops it reading this chart (its path, its automated sync) would lock itself out,
  so a test fixes those fields; past it, `cluster.sh up` is the repair.
- **The way back.** `selfManaged: false` in the root chart's values: the bootstrap stays as
  it last was (`Prune=false`, `IgnoreExtraneous`) and `cluster.sh up` is again what changes it.

`scripts/bootstrap-drill.sh` proves each on kind in the adopter run (RUNBOOK, Adopter e2e).

`up` is two steps, split where a cluster stops being kind's (PT-116). `cluster.sh create`
makes what only kind needs: the cluster, a LoadBalancer implementation (cloud-provider-kind,
which gives a `LoadBalancer` Service an address on the kind network as a cloud's would; its
own Gateway API and Ingress controllers off), and the front door's forwarders to the
laptop's ports. `cluster.sh install` is everything above, on whatever cluster the
kube context points at, and names nothing kind-specific. Another cluster gets its own
`create` (a cloud's Terraform, PT-114) and the same `install`; what one must provide is the
[Cluster contract](#cluster-contract).

```mermaid
flowchart TB
  CS["scripts/cluster.sh install<br/>Helm: Argo CD, on a fresh cluster"] --> Root["Application platform (root)<br/>parameters: revision, arch, components"]
  Root --> WP["wave -2<br/>platform-project, priority-classes"]
  WP --> WB["wave -1<br/>external-secrets, cert-manager"]
  WB --> W0["wave 0<br/>secret-store · cloudnative-pg, barman-cloud · metrics-server<br/>envoy-gateway, gateway, tool-routes · argo-rollouts · argocd<br/>monitoring, node-exporter, blackbox-exporter, logs, log-collector · kyverno · backups"]
  W0 --> W1["wave 1<br/>kyverno-policies · the platform's alerts"]
```

| Choice | Why |
| --- | --- |
| The root is a Helm chart | Git can't know a cluster's CPU architecture (the Argo Rollouts plugin is a per-architecture binary), which commit CI is testing, or which components a small cluster skips. They are Helm parameters, set by `cluster.sh` |
| Upstream charts pulled by digest from OCI, values in git beside them | The version says what it is, the digest that it can't change; `tests/test_platform.py` checks each version still resolves to its digest. Values are `deploy/kind/*-values.yaml`, read at the root's revision |
| Waves by what a child needs | The AppProject before the children it limits; External Secrets and cert-manager before the charts that read their Secrets and certificates; the policies and the Argo CD alerts after the slow charts whose webhook and CRDs they need. What needs only fast CRDs (the Gateway) stays in wave 0 and lets the sync retry cover the race |
| The Prometheus operator after its CRDs | Inside the monitoring child, the operator, Prometheus and Alertmanager are in wave 1, the stack's CRDs in wave 0: the operator checks its CRDs once, at start-up, and never runs the controller of one that wasn't there yet (a fresh cluster's Prometheus then never starts). A retry can't cover that race; a wave can |
| Retries order a fresh cluster | A child that has never synced doesn't hold its wave, so on a new cluster all are created at once; one whose dependency isn't ready fails and retries with a short backoff |
| A `platform` AppProject, kept from git | The platform must create CRDs, ClusterRoles and webhooks; apps must not. Neither project may deploy into the other's namespaces |
| No finalizer on the children | Deleting a child, or the root, orphans its resources instead of deleting the monitoring stack or the admission webhook |
| Server-side apply and diff | Several charts' CRDs are too big for client-side apply, and fields other controllers write (webhook CA bundles) are not drift |
| Argo CD under itself, bootstrapped by Helm | The usual pattern: Helm installs it once, then its `argocd` Application owns the same pin and values, so a change to them lands on merge like any other (PT-109; until then one needed `cluster.sh up`). A bad change can stop the thing that would sync its fix, so: its CRDs are never pruned, `cluster.sh up` leaves it to the Application but `ARGOCD_HELM=1` re-installs it with Helm, and the RUNBOOK (Argo CD broke itself) says when. Helm's release records and field ownership are removed once the Application has adopted it, as for the charts before it (PT-104) |
| metrics-server vendored | The release manifest, byte for byte, with its SHA-256; a kustomize patch adds the kind-only flag ([resource metrics](#c-metrics)) |

### Profiles

kind's values (`deploy/kind/*-values.yaml`) are every cluster's base. A cluster that differs
gets a profile, `deploy/profiles/<name>/` (PT-119): `install` takes it as `PROFILE=<name>`
and does two generic things with it, never a branch on its name. It adds the profile's
`platform.yaml` to the root's values (which components the cluster skips), and sets the
root's `profile` parameter, so each chart child layers the profile's file of the same
name over kind's (`ignoreMissingValueFiles`: most charts need none). Without a profile,
nothing is added and kind renders as before. A profile's `platform.yaml` may also list
environments the cluster runs suspended (`suspendedApps`, as `enabled: false` does, for
the apps' ApplicationSet in the platform chart), for an app whose keys only a person
loads, into the laptop's store (the gke and eks profiles: deploybot, links' release bot).
It may give one environment values of the cluster's own (`appValues`, over the app's files
and the cluster's values) and run more than one front door proxy (`frontDoorReplicas`, with
a PodDisruptionBudget): the gke and eks profiles give shortly-staging two pods and two
database instances, and the front door two proxies, for the node drill (PT-301). They run
two of CloudNativePG's operator, one a node: with one, a drained node's failover waited for
a new operator to label the new primary (PT-348). That spread counts each version's
pods apart, or an upgrade could put both new ones on one node. On GKE shortly-prod asks for
100m a pod, not 500m, so that everything fits on one node during the drain. A
dispatched cloud run's `staging_replicas` overrides shortly-staging's pods for that run
only, as a root Helm parameter `cluster.sh` sets (`STAGING_REPLICAS`), which beats the
profile's file: nothing is committed (PT-316). Their
chart files make Argo CD's server, repo server and ApplicationSet controller and Envoy
Gateway's controller two each, with a PodDisruptionBudget (PT-302; kind: one each, no
memory to spare), and the Barman Cloud plugin two, one a node: CloudNativePG's operator
stops reconciling while it can't reach the plugin, which held a switchover 30 s (GKE run
50463341047); Kyverno's admission controller is two everywhere. Argo CD's application
controller stays one: more replicas shard clusters, and one cluster goes to one shard;
failing it over across replicas (`dynamicClusterDistribution`) makes it a Deployment, where
the teardown and `cluster.sh` address its StatefulSet. A drained node's controller starts
on the other node. These are the clouds' differences from kind; `differences.yaml` lists
only where gke and eks differ from each other. A
difference that a values file can't express is a [Cluster contract](#cluster-contract)
leak: it is fixed in the contract or recorded there.

The `eks` profile (PT-156) is written from the contract's EKS column, before any EKS
cluster: `ebs-csi-default-sc` (gp3) named for Prometheus, the platform's metrics-server on.
One leak it can't express yet: metrics-server keeps kind's `--kubelet-insecure-tls` (a
kustomize patch, not a values file). The NLB's annotations come from create's `gateway_service` (PT-157).
`tests/test_cloud_parity.py` keeps "the clouds differ only by the create step and a
profile" true on every PR, in about a second. It renders the platform chart for gke and eks
as `install` would, from fixture create outputs (`tests/cloud-parity/`), with each chart
child's values files merged. Every path where the two renders differ must be listed in
`deploy/profiles/differences.yaml` under a contract item. A GKE-only value put into a file
both share renders the same on both, which a diff can't see. So each entry also names each
cloud's values, which with the providers' domains are that cloud's markers, and one cloud's
marker anywhere in the other's render fails, naming the path. A value no entry names yet
still gets through.

### Components

Each platform component, the Application (or script) that installs it, and its role. Versions
and digests are in `deploy/argocd/platform/values.yaml`; values in `deploy/kind/`.

| Component | Application · namespace | Role |
| --- | --- | --- |
| Argo CD | `argocd` (bootstrapped by `cluster.sh` with Helm) · `argocd` | GitOps: syncs the platform chart, the policies and `apps/` from `main`, and renders each app's service chart into its namespaces |
| External Secrets Operator | `external-secrets` · `external-secrets` | Copies each secret from the secret store to the namespaces that use it, from ExternalSecrets |
| Secret store | `secret-store` · `secret-store` | The source of every platform and app secret, and the ClusterSecretStores that bound who may read which (below, The secret store) |
| cert-manager | `cert-manager` · `cert-manager` | Issues the certificates CloudNativePG and the Barman Cloud plugin talk mutual TLS over, and External Secrets' webhook certificate |
| CloudNativePG | `cloudnative-pg` · `cnpg-system` | Operator that runs each app's Postgres from the `Cluster` its chart renders: failover, base backups, point-in-time recovery |
| Barman Cloud plugin | `barman-cloud` · `cnpg-system` | CloudNativePG's backups (base backups and WAL) to the bucket |
| SeaweedFS | `backups` · `backups` | The S3 bucket the backups go to: a container beside the kind node with its data on a Docker volume that `cluster.sh down` keeps, which the `backups` Application names in the cluster (kind only: a cloud bucket elsewhere, [bucket](#c-bucket)) |
| Backup copy | `backup-copy` · `backups` | An hourly job that copies the backup bucket to one in GCS, off the laptop (PT-350), where the store has its keys (`components.backupCopy`) |
| Envoy Gateway | `envoy-gateway` · `envoy-gateway-system` | Gateway API implementation: runs the Envoy proxies of the front door and ships the Gateway API CRDs |
| Gateway | `gateway` · `gateway` | The front door: one Gateway, routed by hostname, with an `http` listener for apps and a `tools` one for the platform's UIs |
| Tool routes | `tool-routes` · `argocd` | HTTPRoutes for Argo CD, Grafana, Prometheus and Alertmanager on the `tools` listener (Headlamp's comes with its own Application) |
| Argo Rollouts | `argo-rollouts` · `argo-rollouts` | Prod's canary releases, shifting traffic through the Gateway API traffic-router plugin and judging each step by analysis |
| metrics-server | `metrics-server` · `kube-system` | Resource metrics for `kubectl top` and the HorizontalPodAutoscalers |
| kube-prometheus-stack | `monitoring` · `monitoring` | Prometheus Operator, Prometheus, Alertmanager (to Slack, by namespace), Grafana and kube-state-metrics: each app's ServiceMonitors, rules and dashboards come with its chart |
| VictoriaLogs | `logs` · `monitoring` | Keeps every pod's log lines and the cluster's events, queried from Grafana |
| Log collector (vlagent) | `log-collector` · `log-collector` | Sends every pod's log lines from the node to VictoriaLogs (Pod Security `privileged`: reads the node's files) |
| Tempo | `traces` · `traces` | Keeps the apps' traces for a day, queried from Grafana (only with `components.traces`: CI and cloud runs, not the laptop) |
| Trace collector (OpenTelemetry) | `trace-collector` · `traces` | Where the apps send their spans (OTLP); hands them to Tempo (only with `components.traces`) |
| Event exporter | `event-exporter` · `event-exporter` | Writes every Kubernetes event as a log line, so events outlive the API server's hour |
| Headlamp | `headlamp` · `headlamp` | The cluster's objects and a map of how they connect, in a browser at `headlamp.localhost` on the `tools` listener: no login, every visitor reads as one ServiceAccount bound to the agent's read-only role, so no Secrets and no writes (kind only, `components.headlamp`; RUNBOOK, Headlamp) |
| node-exporter | `node-exporter` · `node-exporter` | The node's CPU, memory and disk for Prometheus (`privileged`: reads the node's files) |
| Blackbox exporter | `blackbox-exporter` · `monitoring` | Asks each hostname through the front door every minute, as a user would |
| Kyverno | `kyverno` · `kyverno` | Admission control: the webhook that runs the admission policies |
| Admission policies | `kyverno-policies` · `kyverno` | Release provenance and the image allowlist for app namespaces (below, Admission policies) |
| Provenance canary | `provenance-canary` · `provenance-canary` | Every 15 minutes, a dry-run Pod with a released image, so a policy that refuses releases is noticed before a deploy |
| Chaos drill | `chaos-drill` · `monitoring` | Every Monday, kills the External Secrets controller's pod and keeps it unscraped until its alert reaches Alertmanager, then checks both come back (RUNBOOK, The chaos drill) |
| Bootstrap check | `bootstrap-check` · `monitoring` | Every day, compares the live `platform-bootstrap` with git's and fails, a problem in servicemonitor, when a merge didn't reach it (RUNBOOK, Platform bootstrap drift) |
| Staging's deploy status | `staging-status` · `monitoring` | Every 5 minutes, posts `deploy/<app>-staging` on GitHub for each staging Application Synced and Healthy (only with `components.stagingStatus`; RUNBOOK, Staging's deploy status) |
| The GitHub login's secret | `github-login` · `argocd` | Copies Argo CD's OAuth app's client ID and secret from the store (only with `components.githubLogin`, which also turns on Argo CD's Dex; [Signing in to the tools](#signing-in-to-the-tools)) |
| Platform AppProject | `platform-project` · `argocd` | What the platform's Applications may deploy, and where (wave -2) |
| Priority classes | `priority-classes` · cluster-wide | Which pod gives way when a node is short of room (wave -2; [Priority classes](#priority-classes)) |
| The platform's alerts | the root (`templates/monitoring.yaml`) · component namespaces | Scrapes, probes and PrometheusRules that watch the components above (wave 1) |

What the children are for:

- **Front door.** One Gateway (Gateway API, served by Envoy Gateway), routed by hostname.
  Gateway API rather than Ingress because weighted backends are in the spec, which the
  canary needs. Two listeners: `http` admits routes from app namespaces only, `tools`
  (Argo CD, Grafana, Prometheus, Alertmanager, on its own port) from `argocd` and
  `monitoring` only, so no namespace can capture another's hostname and no tool is reachable
  on the users' listener. An app that is a tool (the ServiceMonitor page) is added to
  `tools` by its namespace's name, never by a label, and its route names the listener (the
  service chart's `gateway.sectionName`), so it isn't served on `http` as well. The proxies'
  Service is type `LoadBalancer`, as on a cloud: the cluster's load balancer gives it an
  address and the Gateway reports that address (PT-117,
  [LoadBalancer](#c-loadbalancer)). On kind the load balancer is cloud-provider-kind's, an
  Envoy container on the kind network (`kindccm-*`). The laptop can't reach that network
  (Docker Desktop's VM), and cloud-provider-kind publishes a load balancer only on random
  host ports, so one forwarder container per listener carries 127.0.0.1:8080 and :8090 to
  it by its container's name (kind only): the part a cloud's DNS record plays. They outlive
  releases, sleep and a new load balancer address, which a `kubectl port-forward` doesn't.
- **Monitoring and logs.** kube-prometheus-stack: the operator's CRDs make scraping, rules
  and dashboards part of each app's chart. Alertmanager routes by namespace to Slack.
  VictoriaLogs keeps every pod's log lines, sent by a collector, and the cluster's events,
  which an exporter writes as its own log lines (the API server keeps them an hour; no
  second way into the store); node-exporter reports the
  node's CPU, memory and disk. Those two read the node's files, so each runs alone in a
  namespace of its own, the only two at Pod Security `privileged`. Argo CD is scraped and alerted on too (tickets,
  not pages): with GitOps, a sync that silently stops is a deploy that silently never
  happens. So is the log pipeline: logs that stop arriving fail nothing either, until the
  day they are needed. And External Secrets (warnings): a sync that fails leaves a stale
  Secret and no error. And cert-manager (warnings): a renewal that fails leaves a
  certificate that works until the day it expires. And Kyverno (warnings): with its one
  admission pod down, no Pod can be created in an app's namespace. And CloudNativePG
  (warnings): its operator down, or a database whose last base backup is over a day old,
  for every app's database from one rule rather than one per app. And a platform pod
  restarting more than twice per node restart plus a margin (tickets, PT-294): a laptop
  wake that restarts the node restarts every container, and a second time those that start
  before the API server. cert-manager's controller is left out, as it also restarts by
  design at sleeps that leave the node running (its liveness probe's clock check restarts
  its renewal timers). Turning that probe off would make renewals late by as long as the
  laptop slept, and lease timing doesn't change any restart count. And Argo Rollouts
  (warnings): its controller down, or a canary aborted by an analysis that errored (it
  couldn't measure) rather than failed, the platform's to fix. And a route with no
  backend, read from the HTTPRoute's status through kube-state-metrics (custom resource
  state) rather than from Envoy: the proxy counts its own 5xx per listener only, and only
  when someone asks, while the status names the route and kube-state-metrics already runs.
  The dashboards' deploy marks are read the same way, from each Argo CD Application's last
  sync: Argo CD's own metrics name no revision, and this needs no Grafana API token, which
  Argo CD's notifications into Grafana would. And each hostname, asked for through the
  proxies every minute by a blackbox exporter, as a user would: everything else that watches
  an app goes around the Gateway, and a quiet app's broken route burns no SLO budget. The
  hostnames are a list in git (Prometheus can't discover an HTTPRoute), which CI checks
  against the apps' rendered routes. Details: RUNBOOK. servicemonitor's Graph draws each
  route the same way, from the HTTPRoute objects through kube-state-metrics (its hostnames
  and backend Services, and each EndpointSlice's Service for the pods behind them), not
  from Envoy's traffic: Envoy names a route but not its backends, and has no series for a
  route nobody has used yet. Envoy adds only how a route is doing (requests, latency,
  healthy endpoints).
- **GitHub in Grafana** (PT-397). With `components.grafanaGithub`, Grafana has a `GitHub`
  data source (the `grafana-github-datasource` plugin, pinned): the workflows, their runs and
  a commit's check runs in the org's repositories, asked of GitHub's API when a panel is
  opened; nothing is stored here. It signs in as a GitHub App rather than a personal token:
  the App's key doesn't expire and reads only what the App was given (Actions, Checks and
  Metadata, read-only). The data source has no login of its own, so a Grafana Viewer reads
  through it whatever the App can, private repositories' runs included: the App's
  permissions are the limit, which is why it has no more than those three. Off by default,
  and on only where the store has the App's key (RUNBOOK, GitHub in Grafana). The plugin
  lists jobs for one ref only (check runs), so a job's history isn't there. The `CI`
  dashboard ships with the component and reads one workflow of one repository. Pass rate
  and duration are worked out in the dashboard from the list of runs, fetched once and
  shared by its panels, because the plugin's own totals come as text; it opens on two days and doesn't refresh, since every view pages GitHub.
- **Traces** (PT-174). An app that sends spans sends them over OTLP to an OpenTelemetry
  collector, which hands them to Tempo; Grafana reads Tempo (a data source of its own).
  NetworkPolicies let every app namespace reach the collector's two OTLP ports, and only
  the collector and Grafana reach Tempo. A collector in between, rather than apps writing
  to Tempo, so the store can change without any app's values changing, and so the
  collector can batch and drop under memory pressure. Tempo runs as one binary with its
  traces on an emptyDir for a day, since nobody reads older traces on a cluster that
  lives for hours.
  It runs only where `components.traces` is on (`cluster.sh`'s `TRACES=1`): the kind e2e
  and the cloud run, not the laptop (Emrah, 2026-12-06). The laptop node has no memory to
  spare (RUNBOOK, Node memory). There, the path would ask for 256 MiB of requests (Tempo
  192, the collector 64) and up to 704 MiB of limits, first guesses that a run's
  measurement replaces before it goes anywhere it shares a node. Off, the platform chart's
  render is byte for byte what it was. Where it runs with the apps under the platform chart
  (the cloud run), the ApplicationSet sets every app's `otel.endpoint` to the collector, and
  the service chart then opens the app's egress to it (`networkPolicy.otelTo`): an app that
  sends nothing costs nothing. Instrumenting an app is its own repo's work: links'
  shortly and app-template's python-template send spans. The checks ask an app for its own
  span only when its values pass `otel.endpoint` on as `OTEL_EXPORTER_OTLP_ENDPOINT`, so an
  app that sends none isn't failed for it; kind's e2e, which installs the app with helm,
  sets `otel.endpoint` itself, as the ApplicationSet does (PT-181).
  A trace and its request's log lines are joined by the trace ID, which an app that sends
  spans logs as `trace_id`: Tempo's data source links a span to those lines in
  VictoriaLogs, and VictoriaLogs' links a line back to the trace (PT-192; RUNBOOK, Follow
  one request). A field, not a stream, so a trace costs the store nothing extra to index.
- **The chaos drill** shows an alert works by setting it off: a promtool test proves a rule's
  expression, not that the metric it reads still exists, that it reaches Alertmanager or
  that the component comes back. One component to start with, whose absence breaks
  nothing that runs (External Secrets' controller: Secrets keep their values); not
  Kyverno's admission webhook or the front door. Its alert waits 10 minutes and a deleted
  pod is back in seconds, so the drill kills the pod once, behind a NetworkPolicy that
  keeps Prometheus out until the alert fires. It doesn't scale to zero, which Argo CD's
  self-heal would undo, and it doesn't delete each new pod as it appears: that churned 3-4
  pods a second and most of the node's CPU (PT-110, run 1). The price: for those 10
  minutes the controller runs, unseen, rather than being gone. A CronJob, so it runs where
  the cluster runs, with the standard library's Python (no image of our own) and RBAC
  narrowed by an admission policy to the controller's pods and that one NetworkPolicy. A
  failed drill is a failed Job, which `KubeJobFailed` reports like any other, unless a laptop
  sleep holds it back (RUNBOOK, What a laptop sleep holds back).
  A run made up right after a cluster start waits up to 15 minutes for the controller to
  settle instead of failing on its first look, and a week with no completed drill is an
  alert of its own, `ChaosDrillMissed`, read from the CronJob's last success: the failed
  Job's alert is held back after a wake and goes with the Job, the missing week doesn't
  (PT-390). A drill that gives up still fails its Job: a success would hide the week.
  The cloud runs run it once too (PT-303), so a fresh cluster proves a real fault's alert
  reaches a receiver, firing and resolved, not only that the Watchdog does: the same Job,
  with the rule's 10 minutes cut to 1 by a copy of the live rule that Argo CD doesn't
  track: about 5 minutes more instead of 13, as EKS's run already took 42 of its 45.
- **Databases and backups.** CloudNativePG runs each app's Postgres from the `Cluster` its
  chart renders: failover, base backups and point-in-time recovery from an operator
  instead of a hand-rolled StatefulSet and dumps. Backups go through the Barman Cloud
  plugin, which talks to the operator over mutual TLS (hence cert-manager), to a bucket in
  a bucket outside the cluster (SeaweedFS beside the kind node, [bucket](#c-bucket)), so a rebuilt
  cluster finds its backups. `cluster.sh up` creates a rebuilt cluster's databases from
  them, before Argo CD would create them empty, and moves each old folder aside so the new
  Cluster can archive (PT-186). Helm can't see the bucket, so this choice can't live in the
  service chart. Once healthy, the Cluster gets the chart's bootstrap back (read only at
  creation), so Argo CD adopts it as rendered.
- **A copy of the backups off the laptop** (PT-350): an hourly job copies the bucket to GCS
  ([its bucket](#the-gcp-foundation)). rclone, not a second archive target: the plugin writes to
  one ObjectStore, and a database must not wait on the internet to archive its WAL. The
  writer can't overwrite, so a file that differs from its copy fails the run instead of being
  skipped. A backup's `backup.info` goes last, so a run cut short leaves no backup that looks
  whole. The copy's alert reads the job's last success and allows for a laptop sleep. A daily drill
  restores prod's database from the copy.
- **Argo Rollouts**, with its Gateway API traffic-router plugin from the project's own
  image (`ghcr.io/argoproj-labs/rollouts-plugin-trafficrouter-gatewayapi`, signed with
  cosign upstream), pinned by digest per architecture. An init container copies the binary
  into a volume the controller loads it from (`file://`), so a pod start downloads nothing
  and a GitHub outage can't crash-loop the controller (PT-168).

### Priority classes

Four classes (PT-380, `deploy/platform/priority-classes/`) say which pod gives way when a node
has no room for another pod's requests: the scheduler evicts a lower pod to place a higher
one. Room is requests, not use. A kubelet that evicts for memory use also looks at the class,
among the pods over their requests; kind's never does (its `evictionHard` has no
`memory.available`), so on the laptop a full memory still ends as in RUNBOOK, Node memory.

| Class | Value | For |
| --- | --- | --- |
| `platform` | 1000000 | What prod itself needs: controllers, Argo CD, the front door, monitoring |
| `prod` | 100000 | Every pod of `<app>-prod`: the app, its database, workers and jobs |
| (none) | 0 | What nobody classed: an operator's own jobs, kind's volume provisioner |
| `staging` | -5 | Every pod of `<app>-staging`, and of the tools in `<app>-ops`, which no user of an app waits for |
| `batch` | -10 | What can run later: drills, canary checks, databases restored to test a backup |

- **The platform's pods name `platform` or `batch`**, in each chart's values;
  `tests/test_priority_classes.py` renders every one but EKS's load balancer controller, whose
  chart names `system-cluster-critical` itself, and fails on a pod without. Seven Helm hook
  pods are the exception: their charts have no value for it. The apps' pods get theirs from
  the service chart, by the environment's name; one of a chart before it has none.
- **A running database gets its class late.** CloudNativePG doesn't recreate an instance for it,
  so until something else does, the database has no class (0) while its app's pods are `prod`.
- **Staging is below no class at all.** An app's staging moves to a new chart before its prod.
  With a positive value, staging would outrank prod between the two merges.
- **Applied before Argo CD.** The API server refuses a pod whose class doesn't exist, and Argo
  CD's own pods come first on a new cluster: `cluster.sh install` applies the file, then the
  Application keeps it.
- **Proven on kind.** `scripts/priority-drill.sh` fills a node and asks for one more pod: without
  classes it stays Pending, with them a staging pod is evicted for the prod one.
- **And on the clouds.** The node drill fills the other node's CPU requests with `batch` pods, so
  what it drains, a database's new primary included, finds room by evicting some of them.

### Signing in to the tools

With `components.githubLogin` (PT-382), people sign in to Argo CD and Grafana with their own
GitHub accounts. Off, which is the default, neither tool knows of it: no Dex, no button. The
shared admin logins stay either way, for break glass.

| Who | Argo CD | Grafana |
| --- | --- | --- |
| The org's admin team (`githubLogin.adminTeam`) | `role:admin` | org role Admin |
| Anyone else in the org | `role:org-reader`: sees Applications and their resources, projects, repositories and clusters | Viewer |
| Anyone outside the org | Refused | Refused |

- **Not the built-in `role:readonly`.** It also reads every pod's logs through Argo CD, prod's
  included. A Grafana Viewer can still query VictoriaLogs, whose data source has no login of
  its own: the logs are not kept from the org, only not handed out twice. Neither role opens a
  shell in a pod (`exec.enabled: false`).
- **Team Admin in Grafana isn't server admin.** Server admin adds managing users and the login
  settings, which GitHub and git decide; only the break glass login has it.
- **Two OAuth apps, one per tool.** GitHub allows several callback URLs on one app, but a client
  secret works for all of them. With two, each tool holds only its own. Argo CD's comes through
  a store whose reader may get that one Secret.
- **Neither tool waits on GitHub or the secret.** Argo CD's ExternalSecret is in an Application
  of its own, so Argo CD's own sync never depends on it; Dex starts without the secret and
  takes it when it comes. Grafana's reads the store with `find`, which succeeds when nothing is
  there, and its environment references are optional. The admin logins don't use GitHub.
- **A session ends within a day.** Both tools ask GitHub at sign-in only, and a session lasts
  24 hours. A token an admin made in either tool outlives it.
  [RUNBOOK](RUNBOOK.md#signing-in-to-the-tools) says how to end both at once.
- **Plain HTTP.** Argo CD's `url` becomes `http://`, as it is served: the callback and the
  session cookie's Secure flag follow it. The chart's `https://` would send people back from
  GitHub to an address nothing serves. The front door listens on 127.0.0.1 only.
- **NetworkPolicies.** Dex takes requests from Argo CD's server only (the chart's policy). No
  rule was opened for GitHub: Argo CD's pods and Grafana have no egress policy.

## Admission policies and the deploy gate

Two layers enforce one rule, that our images run only as releases:

1. **`scripts/verify-image.sh`**, the deploy gate an app's deploy and promote scripts run:
   a clear error before anything changes. It exits 1 (REFUSED) on an image that fails the
   rule, and 2 (UNAVAILABLE) when Sigstore's verifier can't start, after a few retries: the
   image is unverified, so nothing deploys either way, but the message doesn't blame it.
2. **Kyverno**, at the API server: the same rule for every other path (`kubectl`, a
   compromised laptop, a hand-edited digest).

The rule is keyed by identity, not by a list of apps. An image
`ghcr.io/easypeasyops/<repo>/<app>` must be referenced by digest and carry SLSA provenance
signed (Sigstore, keyless, logged in Rekor) by `easypeasyops/<repo>`'s `release.yml`
running at an `<app>/vX.Y.Z` tag. So CI builds, forks and branches don't qualify, one repo
can't vouch for another's images nor one app for another's, and a new app is covered with
no policy edit. `tests/test_admission_policies.py` runs the policies through the Kyverno
CLI (offline cases and the real registry) and asserts the gate and the policy agree. On a
live cluster, the e2e's step 6 (`admission_refuses` in `scripts/lib/e2e-checks.sh`, PT-171)
dry-runs a foreign image and an unreleased one of the app in each app namespace, on kind and
in the GKE and EKS runs, and fails unless `app-allowed-images` and `require-release-provenance`
refuse them by name.

| Policy | Rule | In kind |
| --- | --- | --- |
| `require-release-provenance` (ImageValidatingPolicy) | The rule above, for every container of a Pod (init and ephemeral included) in an app namespace, and for the Pod templates of Deployments, StatefulSets, Jobs, CronJobs, ReplicaSets and DaemonSets | Deny |
| `app-allowed-images` (ValidatingPolicy) | Pods in an app's namespaces run only that app's release, or the images the chart and its drills bring: Postgres 17, Redis 8, k6, CloudNativePG's. In kind, also the app's own local build (`<app>:dev`, `<app>:e2e`; [egress](#c-egress)) | Deny |

- **They need each other.** The first looks only at our images, so alone it is dodged by
  running some other image; the second closes that. Local builds are how the cluster is
  developed, so they pass through one named exception (`localBuild`): the namespace's own
  app's name with a `:dev` or `:e2e` tag, nothing in front, checked per image. A real
  cluster drops it ([egress](#c-egress)).
- **Tags are refused, not resolved** (`mutateDigest: false`): what was verified is what runs.
- **Fail closed.** The gate refuses without `gh`, the network or an attestation; the
  policy's webhook refuses new Pods if Kyverno, the registry or Rekor can't be reached.
  Running pods are not affected. `INSECURE_SKIP_VERIFY=1` skips the gate only, loudly.
- **Re-checked in the background every 6 hours.** An image can't change after admission,
  but the policy can, and so can whether its attestation still verifies: Kyverno's reports
  controller re-verifies running pods into PolicyReports, and a failing pod raises
  `RunningPodFailsPolicy`. A policy change re-checks at once; the 6-hour interval
  (`backgroundScanInterval`, one setting for every policy) is for the rest. Uncapped, this
  re-check once took about a core on the kind node and slowed every request: the reports
  controller has a 500m CPU limit (PT-208).
- **Kyverno ImageValidatingPolicy (CEL)** rather than Sigstore's policy-controller: Kyverno
  also runs the allowlist, and its CLI tests the same engine offline.

A policy change says in its PR which images it newly admits or refuses.

## The secret store

No secret is in git. The `secret-store` namespace holds the
source of every secret; External Secrets copies each to where it is used.

```mermaid
flowchart LR
  gen["Admin logins<br/>Keychain, immutable"] --> store[("secret-store<br/>namespace")]
  hand["Loaded by hand<br/>Slack bot token, app keys,<br/>staging-status App key,<br/>the backup copy's keys"] --> store
  store -->|"platform<br/>may read all"| p["monitoring, backups"]
  store -->|"backup-bucket<br/>one Secret"| a["app namespaces<br/>database backups"]
  store -->|"backup-copy<br/>two Secrets"| c["backups, restore-drill<br/>the copy off the laptop"]
  store -->|"argocd-github-login<br/>one Secret"| g["argocd<br/>its GitHub login"]
  store -->|"app-stores.yaml<br/>one Secret each"| o["that app's namespaces<br/>secretEnv"]
```

| Choice | Why |
| --- | --- |
| A store inside the cluster (External Secrets' Kubernetes provider) | No secrets server to run, unseal or back up on a laptop. A real cluster points the ClusterSecretStores at a secret manager and no consumer changes ([secret backend](#c-secrets)) |
| Several ClusterSecretStores, each with its own reader | A store's conditions say which namespaces may use it, not which Secret each may read. So what the app namespaces can reach is bounded by the reader's Role: `backup-bucket` may get the bucket's keys only, `backup-copy` those and the copy's, for the platform's namespaces alone (its reader key opens every database's backups), `argocd-github-login` Argo CD's OAuth app and nothing else, an app's store that app's one Secret only, and only namespaces labelled with that app may use it |
| Admin passwords kept in Keychain, written once into an immutable Secret | `cluster.sh create` copies Grafana's into the store, and Argo CD's bcrypt hash into `argocd-secret`, from Keychain (`scripts/lib/admin-logins.sh`): a rebuilt cluster keeps both logins (PT-204). The first time, it saves what the cluster already has, or a new one. A Password generator in the cluster (until PT-204) made a new one with every cluster, and its first sync overwrites an existing Secret, so it couldn't be seeded. `immutable: true`: a value is replaced only by deleting it. Without Keychain (Linux, CI) each cluster gets a new Grafana password, and Argo CD makes its own. Grafana's read-only login `viewer` (PT-345) is kept the same way; Grafana's database is an emptyDir, so a container beside Grafana (`files/grafana-viewer.py`) makes the user, or resets its password, through Grafana's API at every start, where a PostSync hook would run only on a sync and a service-account token would die with the pod. It is on only where the store has the password (`components.grafanaViewer`, as Slack): elsewhere its ExternalSecret would hold the monitoring sync for good |
| Consumers derive the rest | The ExternalSecret beside the chart that reads it templates the user name or config file around the stored value, and syncs before the workload |
| Loaded by hand what can't be generated | Slack's bot token or an app's API key comes from somewhere else: `scripts/load-slack.sh` (once, into Keychain, on the laptop only; `cluster.sh up` copies it: [secret backend](#c-secrets)), `scripts/load-app-env.sh` (into Keychain too, which `up` copies from, PT-196), `scripts/load-staging-status-key.sh` (the staging-status App's key, into Keychain too, which `cluster.sh create` copies from, PT-353, PT-402), `scripts/load-backup-copy.sh` and `scripts/load-github-login.sh` (into Keychain too, PT-350, PT-382) and RUNBOOK say how, and the value never passes through git, chat or a ticket. Nothing the platform needs to come up may wait on one: Slack is wired only where `cluster.sh` finds the token in the store (`components.slack`), so a cluster installs without it; with Slack on (unless `SLACK=0`), `up` then fails at the end, so a missing token is never silent |

The database's credentials are not here: CloudNativePG generates them into the app's
namespace. `tests/test_secret_store.py` checks each reader's reach and where each value
comes from.

## Cluster contract

What the platform needs from any cluster it runs on (PT-115). The app contract is what an app
gets from the platform; this is what the platform gets from the cluster beneath it. kind is
one implementation, made by `cluster.sh create`; a managed cloud (GKE, PT-114) is the second,
made by its own create step. `cluster.sh install` is the same on both and assumes only what
this table lists. The GKE column is what the GKE run (`gke-e2e.yml`) runs on, first green end to
end on 2026-12-02 (run 46972964586, apps on); where a run hasn't shown an item yet, its cell says so.
The EKS column is the third (epic PT-136): planned before any AWS code (PT-151), then shown
by the EKS run (`eks-e2e.yml`), first green end to end on 2026-12-10 (run 48470970232, apps
on, PT-157), with what each item took to get there.

| Item | Why | kind today | GKE | EKS |
| --- | --- | --- | --- | --- |
| <a id="c-kubernetes"></a>**Kubernetes 1.37 or later**, conformant | Every manifest and the rendered charts are validated against 1.37.0 and the next minor, 1.38.0 (kubeconform, through `scripts/validate-manifests.sh` in `ci.yml`), and an API 1.38.0 removes fails `ci` (pluto). 1.37.0 is what runs: the laptop's node is v1.37.0. A floor of what is tested, not of a feature that needs it | kind's default node image for its release (kind v0.33.0 on the laptop; CI uses `helm/kind-action`'s default). Not pinned in `deploy/kind/cluster.yaml` | A release channel's version at or above the floor: 1.37.1-gke.1552000 in run 46972964586 | 1.37, as GKE's (`kubernetes_version`); every manifest applied unchanged (run 48470970232) |
| <a id="c-nodes"></a>**Nodes: one architecture, room for the platform, privileged pods** | `install` reads the first node's architecture for the Argo Rollouts plugin (amd64 or arm64). The platform's requests are budgeted (`tests/test_cpu_budget.py`, `tests/test_memory_budget.py`). node-exporter and the log collector read the node's files at Pod Security `privileged` | One node: 11902Mi on the laptop, 4000m CPU in CI | GKE Standard (Autopilot refuses privileged pods), a node pool of one architecture, two nodes in one zone, each sized to the budgets plus GKE's own system pods: the node drill drains one and everything runs on the other (PT-301) | Two managed on-demand m6a.xlarge (amd64, 4 vCPU, 16 GB, as GKE's e2-standard-4) in one zone, for the node drill as on GKE: the account's plan denies Spot. Not Fargate or Auto Mode: DaemonSets with host paths, and parity with GKE Standard. The platform and the apps fit on one of them, with the privileged and host-path pods admitted. The node's metadata service (IMDSv2) answers only the node and hostNetwork pods (hop limit 1), so only Pod Identity hands a pod AWS credentials, never the node's role; the run fails if a database pod reaches it (PT-199) |
| <a id="c-storage"></a>**A default StorageClass**, ReadWriteOnce | Each app's Postgres (the chart's `Cluster`), Prometheus, Grafana's plugins, VictoriaLogs and the bucket keep data on PVCs | `standard` (default), rancher.io/local-path, under the node's disk. The platform's values name it (below) | `standard-rwo` (default), Persistent Disk through its CSI driver | The EBS CSI driver add-on, its default class `ebs-csi-default-sc` (gp3, `WaitForFirstConsumer`), its node reading the zone from the Kubernetes node rather than the metadata service (`metadataSources: kubernetes`, PT-199), nodes in one AZ (an EBS volume is in one AZ). The eks profile names it for Prometheus: run 48464117921 named `gp3`, the volume type, and the operator made no StatefulSet (#666). Every PVC bound in run 48470970232; the teardown drains them before the destroy, so no volume outlives the cluster (PT-158) |
| <a id="c-metrics"></a>**The resource metrics API** (`metrics.k8s.io`) | The HPAs and `kubectl top` | The platform's `metrics-server` child, with `--kubelet-insecure-tls` (kind's kubelets serve self-signed certificates) | GKE runs its own metrics-server in `kube-system`: the platform's child must be off there | Not built in: the platform's metrics-server child stays on. It still has kind's `--kubelet-insecure-tls` (a kustomize patch the profile can't drop, [Profiles](#profiles)). shortly-prod's HPA, which Argo CD calls Degraded when it can't get metrics, was Healthy (run 48470970232) |
| <a id="c-loadbalancer"></a>**A LoadBalancer implementation** for the Gateway | Envoy Gateway serves the front door from a Service; on a cluster it is reached through a load balancer | cloud-provider-kind, a container beside the node (`cluster.sh create`): the proxy's `LoadBalancer` Service (`deploy/kind/gateway/gateway.yaml`) gets an address on the kind network, served by its Envoy container. The Gateway takes that address, and without one isn't `Programmed` (`install` waits for it). Forwarder containers publish 8080 and 8090 on 127.0.0.1 and carry them to it | A `LoadBalancer` Service (Envoy Gateway's default) on a Google Cloud load balancer with an external address, which the Gateway takes. Both listeners are on it, and it admits only the run's runner: the run adds the runner's address to create's outputs (`front_door_sources`), and the `gateway` Application patches it into the Service's `loadBalancerSourceRanges`, which GKE makes a firewall rule (PT-149). No internal load balancer: the checks reach both listeners from the runner | Not built in: the platform installs the AWS Load Balancer Controller where create hands its values (`load_balancer_controller`), its webhooks' certificate from cert-manager (Argo CD re-rendered the chart's own CA every sync, #665). The `gateway` Application patches create's `gateway_service` (type and annotations, `run-id` among them) into the EnvoyProxy, and `loadBalancerSourceRanges` becomes the NLB's security group rules: in run 48470970232 the front door was an NLB (`k8s-envoygat-frontdoo-….elb.us-east-2.amazonaws.com`) admitting only the runner's /32 on 80 and 8081 (PT-157). The controller's NLBs, target groups and security groups are made outside Terraform and, left behind, block deleting the VPC: the teardown drains them first (PT-158) |
| <a id="c-bucket"></a>**An object-store bucket** and a way for backup pods to get its credentials | CloudNativePG's Barman Cloud plugin archives WAL and base backups to `<bucket>/<namespace>`; the restore drills read them back | SeaweedFS in a container beside the node (`shortly-backups`, started by `cluster.sh create`), its data and keys on a Docker volume `down` keeps; `s3://cnpg-backups` at `http://seaweedfs.backups.svc:8333`, an ExternalName Service to the container (the chart's `database.cluster.backup` defaults). Static keys: kept with the bucket, copied by `create` into the store, and from there into each app namespace by the `backup-bucket` store | A GCS bucket outside the cluster; the plugin's `googleCredentials` with Workload Identity on each database's ServiceAccount, no keys: the service chart's `database.cluster.backup.credentials: workloadIdentity` (from 1.8.0) | S3, through EKS Pod Identity (the association lives in AWS, nothing on the ServiceAccount): the service chart's `credentials: inheritFromIAMRole` (1.12.0), so the plugin's `s3Credentials.inheritFromIAMRole`, and the restore drill's copies read the same way. Barman Cloud's boto3 picks up Pod Identity's credentials (run pt157-1). In run 48470970232 a base backup and WAL landed in `s3://<account>-platform-<run>-backups/dbcanary-ops/dbcanary-db/` and the drill restored it in 77 s. No IRSA exception needed |
| <a id="c-secrets"></a>**A secret backend External Secrets supports** | Every platform and app secret is read through the ClusterSecretStores (`platform`, `backup-bucket`, `backup-copy` and `argocd-github-login` in kind, one per app); consumers name only the store | External Secrets' Kubernetes provider on the `secret-store` namespace. The Slack bot token and the apps' keys come from the laptop's Keychain (`scripts/lib/slack.sh`, `scripts/lib/app-env.sh`) | Google Secret Manager, each store with its own Workload Identity, so a store still reaches only its own secrets. The stores' names and conditions stay | AWS Secrets Manager, generated values write-only (`secret_string_wo`), as on GKE (PT-141). External Secrets can't act as a store's ServiceAccount under Pod Identity (`serviceAccountRef` is IRSA's; run pt157-1), so its controller acts as a broker role that only becomes the `secret-store` role, once per store, with a session tag naming the store's reader: each store carries `role` and that tag, and a store reads only the secrets tagged with its reader and the run's cluster. Pod Identity's tags are transitive, so the broker's request carries them too (#664). Whoever writes a store chooses whom it acts as, as GKE's `serviceAccountRef` does; app namespaces may not write an AWS store that chains (PT-157). Every store Ready and every ExternalSecret synced in run 48470970232 |
| <a id="c-egress"></a>**Egress to the registries, GitHub and Sigstore** | Argo CD reads git from github.com and the platform's charts from ghcr.io, quay.io and registry-1.docker.io; nodes pull images from the same; Kyverno verifies every release against ghcr.io and Rekor (`rekor.sigstore.dev`) and fails closed without them; Alertmanager posts to Slack; the backup copy writes to `storage.googleapis.com`, and its drill reads from it (kind only) | The laptop's network, through Docker. Apps' local builds come from the node instead (`kind load`), which the allowlist's `localBuild` admits | Public nodes, or private nodes with Cloud NAT. Every image from a registry: no `localBuild` | Nodes in private subnets behind one NAT gateway: Argo CD, the registries and Sigstore reached through it, the provenance policy admitting released images and refusing unreleased ones (run 48470970232) |
| <a id="c-netpol"></a>**A network-policy engine, and how it sees the API server** | NetworkPolicies are the boundary for Redis, the databases, the bucket and the drills. An app with `rbac.clusterRead` reaches the API server only through an `ipBlock` rule (The service chart, above), and which address and port that rule must name is the engine's choice | kindnet (kube-network-policies) judges after kube-proxy's DNAT: the node's address on 6443, so the chart's defaults are the private ranges on 6443 | Dataplane V2 (Cilium). The `kubernetes` Service's endpoint is the control plane's address on 443, which the defaults don't match (a public endpoint isn't in the private ranges); `modules/gke` hands over the private endpoint on 443 (`api_server`). Not yet confirmed by a run: no check reads an app's API-server egress | The VPC CNI with its network-policy agent. The API server is reached through endpoint ENIs in the VPC's subnets on 443, so `api_server` hands over the VPC's range; the platform's policies let Argo CD and the operators reach it (run 48470970232) |
| <a id="c-netpol-enforced"></a>**NetworkPolicy is enforced**, not only accepted | A cluster that stores NetworkPolicies but doesn't enforce them passes every check that only reaches what is allowed: the boundary is gone and a run is still green | kindnet enforces them (kube-network-policies). Checked by the e2e's step 5 ([`netpol_probe`](../scripts/lib/e2e-checks.sh), PT-153): from a pod outside the namespace, each app Service's http port answers and its metrics port (Prometheus only) is refused | Dataplane V2 enforces them; the GKE run's checks run the same step | Enforced: PT-155 turns the VPC CNI add-on's network policy on, and step 5 passed on every app with pods in run 48470970232 (each answers on 80 and refuses 9100 from the probe) |

**Provider-specific blocks come whole from create or the profile.** Where a resource's shape
differs by provider (the ClusterSecretStore's provider, the ObjectStore's credentials, the
LoadBalancer Service's annotations), the whole block comes from the create step's outputs or
the profile's files, and a template puts it in place without reading it. Templates never
branch on the provider: a new cloud is a new module and a new profile, not a new `if`.

**Where GKE is still assumed** (PT-151: what has to change before EKS, and the PT-136 story that changes it):

| Where | What assumes GKE | Item | Removed by |
| --- | --- | --- | --- |
| `deploy/argocd/platform/templates/applications.yaml`, `secret-store` | The provider block comes whole from `cluster.secret_store` (PT-167). Where the reader goes, by provider name (`gcpsm`: `workloadIdentity.serviceAccountRef`) | [Secret backend](#c-secrets) | Nothing: a provider that names its reader says where |
| `charts/service/templates/database.yaml` (backup) | `credentials: workloadIdentity` admits only a `gs://` path and writes `googleCredentials.gkeEnvironment` | [Bucket](#c-bucket) | PT-157: the credentials block comes whole from the bucket output (a chart release; apps move their pin) |
| `deploy/profiles/gke/monitoring-values.yaml` | Names `standard-rwo` | [Default StorageClass](#c-storage) | Nothing: a profile is per provider. `deploy/profiles/eks` (PT-156) names `ebs-csi-default-sc` |
| `scripts/cloud/gke.sh`, `.github/actions/setup-gke` | The run's GKE hooks: auth and `gcloud`, the Terraform root and state prefix, the control plane's endpoint and status, the secret version's type, the front door's `k8s*` firewall rules, the bucket's listing, the leftovers and the reaper | Kube context, [LoadBalancer](#c-loadbalancer), [bucket](#c-bucket), [secret backend](#c-secrets) | Nothing: hooks are per provider (PT-152). EKS's are `scripts/cloud/eks.sh` and `.github/actions/setup-eks`: the install side (PT-157), the teardown's (PT-158) |
| `scripts/lib/e2e-checks.sh`, `scripts/cluster.sh install` | Nothing found: no `gcloud` and no GKE names outside comments | | |

**A gap EKS doesn't close.** GKE's control plane is reached through an IAM-checked DNS
endpoint (PT-142). EKS has no equivalent: its public endpoint is checked by access entries
only after the connection reaches it. The two runs prove the same platform, not the same
control-plane exposure.

**What stands in on kind.** Each kind-only piece in the repo, and the item it stands in for.

| Workaround | Where | Stands in for |
| --- | --- | --- |
| The node's image is kind's default, and `GOMEMLIMIT` patched onto the API server | `deploy/kind/cluster.yaml` | [Kubernetes](#c-kubernetes), [nodes](#c-nodes): a managed control plane is the provider's |
| `storageClassName: standard` named in three values (Prometheus, Grafana's plugins, VictoriaLogs) | `deploy/kind/monitoring-values.yaml`, `victoria-logs-values.yaml` | [Default StorageClass](#c-storage): naming none would use each cluster's default |
| `--kubelet-insecure-tls` | `deploy/platform/metrics-server/kustomization.yaml` | [Resource metrics](#c-metrics) |
| cloud-provider-kind as the load balancer, and the front door's socat forwarders to it | `cluster.sh create`, `deploy/kind/gateway/gateway.yaml` | [LoadBalancer](#c-loadbalancer): the Service is a cloud's; the forwarders are the laptop's DNS |
| SeaweedFS, its keys, and the chart's default bucket endpoint | `scripts/lib/bucket.sh`, `deploy/kind/backups.yaml`, `charts/service/values.yaml` | [Bucket](#c-bucket) |
| The Kubernetes provider on one namespace; Slack's token from Keychain | `deploy/secrets/store.yaml`, `scripts/lib/slack.sh` | [Secret backend](#c-secrets) |
| `localBuild` (`<app>:dev`, `<app>:e2e`) in the allowlist | `deploy/policies/allowed-images.yaml` | [Egress](#c-egress): images that never left the laptop. Both policies are Deny on kind too (PT-111) |
| `networkPolicy.apiServerTo` (private ranges) and `apiServerPort` (6443) defaults | `charts/service/values.yaml` | [Network policy](#c-netpol) |
| The pod range fixed at 10.244.0.0/16, which an app's prod values trust as its proxy | `deploy/kind/cluster.yaml` (the values are the app's) | [Nodes](#c-nodes): the cluster's pod range |
| `cluster.sh wake` (restarts the controller manager after a sleep), run by the wake watch | `scripts/cluster.sh`, `scripts/wake-watch.py` | Nothing: a laptop's sleep, not a contract item |

**What create hands to install.** A create step makes a cluster that meets the table and
hands `install` these; they become `modules/gke`'s outputs (PT-119). kind's are fixed today.

- **Kube context**: the API endpoint and credentials, as a context `install` gets in `CONTEXT` (kind: `kind-shortly`).
- **API server as the policy engine sees it**: the address range and port for `networkPolicy.apiServerTo` and `apiServerPort` (kind: the private ranges, 6443).
- **Pod range**: what an app may trust as its proxy (kind: 10.244.0.0/16).
- **Bucket**: its URL, its endpoint (none for GCS) and its credential mode, static keys or workload identity (kind: `s3://cnpg-backups`, the SeaweedFS Service, keys).
- **Identities to bind**: the workload identity pool and, for each ClusterSecretStore and for the databases' ServiceAccounts, the cloud identity it acts as (kind: none).
- **Secret store**: the provider and where it is (kind: Kubernetes, `secret-store`; GKE: Secret Manager and its project).
- **Gateway Service**: its type and any annotations, such as an internal load balancer for the tools (kind: LoadBalancer, served by cloud-provider-kind).
- **Components the cluster already has**: those the platform must not install (kind: none; GKE: metrics-server).
- **Load balancer controller**: where the cluster has no LoadBalancer implementation of its own, the values the platform's controller takes (kind, GKE: none; EKS: the AWS Load Balancer Controller's cluster name, region and VPC, `load_balancer_controller`, PT-157).

The architecture and the StorageClass are not outputs: `install` reads the one from the
nodes, and the other is the cluster's default.

**GKE's values, and what isn't expressible yet.** The `gke` profile
(`deploy/profiles/gke/`, [Profiles](#profiles)) turns the platform's metrics-server off
and names no StorageClass for Prometheus, Grafana's plugins and VictoriaLogs. kind keeps
naming `standard`: dropping it there would change a StatefulSet's volume template, which
can't change in place.

What isn't a value for every cluster of a kind comes from the cluster's own create step:
`install` takes its outputs as a file (`CLUSTER_OUTPUTS`, `terraform output -json`) and
hands them to the root as `cluster.<output>`, by the names above, without reading them.
kind passes none, and nothing then reads them.

- `secret_store`: External Secrets' provider block, keyed by its name (`gcpsm`, `aws`). The
  secret-store child builds the same four files with kustomize and a patch that puts the
  block in each ClusterSecretStore unread, with the same conditions, and moves the store's
  reader into it where the provider names one (`gcpsm`: through workload identity). The secrets'
  values are written at create (Terraform).

- `bucket` and `api_server`: where a create step handed outputs, `install` sets
  `components.apps`, so the platform chart renders the apps' ApplicationSet
  (`files/applicationset.yaml`) and adds them to every app's Application as its
  `valuesObject`, over the app's own files (`database.cluster.backup.credentials`,
  `destinationPath`, `networkPolicy.apiServerTo` and `apiServerPort`). The apps root then
  applies only the apps' AppProjects, before the platform. On kind (no outputs) the apps
  root keeps `apps/applicationset.yaml`, unchanged. An app on such a cluster needs a chart
  that has the values (`credentials`: 1.8.0).

These have no way in yet, so a GKE install doesn't meet the contract until they do:

- The restore drills and SeaweedFS (`components.backups`) are S3 with keys.
- `gateway_service`: the tools' listener on an internal load balancer needs a Service of
  its own (the front door, PT-117).

## The GCP foundation

`infra/gcp/foundation/` (PT-118, epic PT-114) is the Terraform for the GCP project the
weekly GKE run (PT-119, PT-120) builds in: what outlives each run. The cluster itself is
not here; Terraform stops at the cluster API, and Argo CD owns what is inside it.

| Choice | Why |
| --- | --- |
| The project is made by hand, once; Terraform takes its ID | A personal account has no organisation or folder to create projects in, and a project Terraform made would hold the bucket with Terraform's own state. One console step instead of a second bootstrap |
| State in a versioned GCS bucket the foundation itself makes | The bootstrap applies once with local state, then migrates (RUNBOOK.md). Versioning keeps the last 10 generations, so a bad write rolls back |
| Providers pinned exactly, with `.terraform.lock.hcl` for linux_amd64 and darwin_arm64 | CI and the laptop install the same provider, checked against the same hashes; `init -lockfile=readonly` in CI fails on anything else. Renovate moves the pin and the lock together |
| Checked offline in CI | `fmt`, `validate` without a backend and `tflint` need no GCP access, so they run on every PR before any account exists |
| CI authenticates through Workload Identity Federation | GitHub's OIDC token is exchanged for a short-lived one: no key in GitHub secrets to leak or rotate. The provider admits this repository by ID (a re-created repository of the same name doesn't inherit it), from main, and only the workflows in `ci_workflows`: a PR, a branch or a fork gets nothing |
| One CI service account, which can't change IAM | It holds what the GKE run needs (cluster, network, disks, secrets, buckets) and read access to plan the foundation, but no role that edits project or service-account IAM, so it can't grant itself more. Applying the foundation stays on the laptop, unlike AWS's (PT-381): an identity that applies CI's access could widen its own, because Google's condition on granting limits the role names, not who gets them, and service accounts and identity pools take no condition on their name. Of the 7 changes after the first setup, 6 were to that access. Plan on main catches drift |
| A pull request plans as a read-only account of its own (PT-342) | `platform-ci-plan`, behind a pool of its own (`github-pr`) that admits only a PR into main from a file named `terraform-plan.yml` (the PR's own copy): CI's account binds every token of the `github` pool, so sharing that pool would let a PR act as it. Viewer, IAM and pool read, billing viewer and the state's objects read; the plan runs with `-lock=false` |
| Infracost's GitHub App prices a PR's Terraform, not a CI job of ours (PT-344) | It was installed already, and needs no API key in this repo, no workflow to pin and no cloud access. The estimate is for a month of 730 hours, so for the runs only its change means something (RUNBOOK, What an infra PR would cost) |
| Pods get access through their Kubernetes service account | GKE's workload identity lets a bucket or a secret grant its role to a Kubernetes service account directly, so CI makes no Google service accounts. The nodes run as their own account with GKE's minimal node role, which CI may only attach |
| The state bucket is out of CI's storage admin | CI administers every bucket but that one and the databases' copy by an IAM condition, and only reads and writes objects in the state bucket: it can't delete it or turn its versioning off |
| The databases' copy is a bucket here, its whole IAM policy set (PT-350) | It outlives every run and the laptop. By default a new bucket lets the project's Viewers read its objects, and `platform-ci-plan`, which a pull request's plan acts as, is a Viewer: prod's data would be one PR away. The policy names the owner, a writer that only adds and lists, a reader, and CI for the bucket's settings and its objects' names, never their content |
| The copies expire by age, at 90 days | The rule deletes by age whether or not newer copies arrive, so it is also how long there is to restore once the laptop is lost. The local bucket keeps 7 days |
| The writer and the reader have keys, made by hand | A key made by Terraform is in its state, which CI reads. Trusting the kind cluster's own tokens would need no key, but each rebuild replaces their signer, and the copy would stop until the next by-hand apply |
| A budget, not a spending cap | Billing budgets alert (email at 50%, 90%, 100%, and on a forecast above the $10 a month), on spend before credits, so free-trial credit doesn't hide a run that left its cluster up; they don't stop anything. What keeps the cost down is that each run destroys what it made, and the reaper (PT-120) whatever a failed run left |

## The AWS foundation

`infra/aws/foundation/` (PT-154, epic PT-136) is the same for the AWS account the EKS run
(PT-155) builds in. It follows the GCP foundation's choices (made by hand once, state in a
bucket it makes, providers pinned, checked offline), but for how it is applied; these are
AWS's own:

| Choice | Why |
| --- | --- |
| A dedicated account, on AWS's Paid plan (from the Free plan), in us-east-2 | Its spend is the platform's, so the budget and "nothing left" cover only runs. The Free plan puts the account in AWS's own organization, whose service control policies deny EKS and EC2 in us-east-1 and us-west-2 |
| State in a versioned S3 bucket with S3's own lock file (`use_lockfile`) | No DynamoDB table to make and pay for. Old versions are kept 10 deep, as on GCS |
| Cost is the account's spend, not a `run-id` query | A Free-plan account has no access to cost allocation tags, so cost can't be grouped by tag. The account holds nothing but runs, one at a time: its daily cost is the run's. Resources still carry `run-id`, for the reaper and the leftover check |
| A budget on cost before credits | As on GCP: alerts at 50%, 90%, 100% and on a forecast above $15 a month (PT-158: the weekly EKS run alone costs $6 to $13 a month), which the sign-up credits would otherwise hide |
| Block Public Access for the whole account, EBS encrypted by default | A new account has both off. Account-wide, they cover every bucket and volume a run makes, whatever the run's own settings say |
| CI assumes a role through GitHub's OIDC provider | No access key to leak or rotate. The role trusts a token whose `sub` is this repository's main branch: a PR, a branch or a fork gets nothing. The repository's tokens carry GitHub's immutable subject, with the owner's and the repository's IDs, so a re-created repository of the same name doesn't match. IAM can't check the workflow file as GCP's provider does, so any workflow on main may assume it; main changes only through a reviewed PR |
| One CI role, which can't change IAM | `ReadOnlyAccess` to plan and to find leftovers, EKS, EC2 and load balancers in the one region, the state bucket's objects, the runs' backup buckets (`<account_id>-platform-*-backups`), writing and deleting secrets tagged `run-id` (never reading a value), and passing the roles the foundation makes (cluster, nodes, the pods') and nothing else. No `iam:Create*` or `Put*` beyond EKS's service-linked roles, so it can't grant itself more |
| Every role but the apply's has a permissions boundary, and the apply's role changes only roles that have it (PT-381) | `platform-boundary` is an allow-list of what those roles use between them, so no role here can do more, whatever its own policies say; a new service goes in it first, from the laptop. `platform-ci-apply` edits `platform-*` roles only while they carry it, and the budget. It can't change itself, take a boundary off, or touch the boundary, the OIDC provider, the state bucket or the account's defaults: those stay a laptop apply. It trusts only a job in the GitHub environment `foundation-apply`, which waits for the owner. The risk the owner accepted (2026-12-29): it may make a role and choose who assumes it, so a compromised approved run could leave a way in that needs no approval, to no more than today's roles can do between them. Keeping that on the laptop too would have left it 2 of the 8 changes made since the first setup |
| A pull request plans as a read-only role of its own (PT-342) | `platform-ci-plan` trusts a token whose `sub` is this repository's `pull_request` and holds `ReadOnlyAccess` only; the plan runs with `-lock=false`, so it writes no lock. A PR's workflow is its own copy and IAM can't check the workflow, nor the base branch, so admitting PRs to the write role would let any pushable branch use its rights unreviewed. It reads the state, sensitive values (the budget email) included |
| A merged change is applied by CI once the owner approves it (PT-381) | From the laptop, main and AWS disagreed until someone remembered, and what was applied was whatever the laptop had checked out. `foundation-apply.yml` plans the merge, waits in the environment `foundation-apply`, then plans again and applies only if the plan is the one approved: a digest, since the repository is public and a saved plan holds values. A run that main has moved past applies nothing. What the apply's role may not change is left to the laptop, named by the run |
| The pods' roles are the foundation's, one per use, scoped by Pod Identity's session tags (PT-155) | CI can't make roles, so a run can't make one per ServiceAccount as GKE's grants do. One role each for the EBS CSI driver, the secret stores, External Secrets' broker, the backups and the AWS Load Balancer Controller serves every run; EKS Pod Identity tags each session with its cluster, namespace and ServiceAccount, and the policies match those tags: a database reads its own run's bucket and writes only under its namespace. The secret stores' role is reached only through the broker, External Secrets' controller's role, which may only become it naming one store in a session tag; Pod Identity's tags are transitive, so the chained session still carries the controller's cluster, and a store reads only secrets tagged with its reader and that cluster ([secret backend](#c-secrets)). The run's module associates them; `tests/pod-identity.tftest.hcl` fails if a condition goes |
| The Paid plan, on-demand nodes | On the Free plan EC2 launches only Free Tier instance types (`RunInstances`: "not eligible for Free Tier", run `manual-1`, 2026-12-06), the largest 2 vCPU and 8 GB: too small for the platform on one node. The Paid plan lifts that; the sign-up credits carry over. Both plans' service control policies deny Spot (`ec2:InstanceMarketType=spot`), `RequestSpotInstances` and `CreateFleet`; only activating advanced features lifts that. One on-demand node costs about $0.17–0.20 an hour, a one-hour run about $0.35 with the control plane and NAT; the second node (PT-301) adds about $0.20 |

## The GKE run

`infra/gcp/modules/gke` (PT-119) is GKE's create step: a cluster that meets the
[Cluster contract](#cluster-contract), and outputs exactly the list of what create hands
to install, one output per item (`kube_context`, `api_server`, `pod_range`, `bucket`,
`identities`, `secret_store`, `gateway_service`, `cluster_components`). `infra/gcp/gke/` is
the root a run applies: it reads the foundation's outputs from its state and keeps its own
under `gke/<run_id>`. Written before any account existed: nothing here has run yet.

| Choice | Why |
| --- | --- |
| GKE Standard, zonal, one node pool of two Spot `e2-standard-4` | Autopilot refuses privileged pods ([nodes](#c-nodes)). One zonal cluster's fee is within GKE's free tier. A hand-started run can ask for a regional control plane instead (`regional`, `regional_control_plane`), a trial: GKE resizes a new zonal one 22 to 25 minutes after creating it, for 5 to 9 minutes in which its API server refuses connections, and an install still syncing then waits it out. A regional one stays reachable; its fee is outside the free tier, the two nodes stay in the zone. 16 GB, 4 vCPU each: the platform's budgets (5421Mi, 905m), the apps (about 1.3 GiB) and GKE's own pods (about 1 GiB) fit on one with room, as they must while the node drill drains the other (PT-301); an `e2-standard-2` doesn't. The pair is 8 of the project's 16 `CPUS_ALL_REGIONS`. Spot is about a third of the price, and a run that loses its node is run again |
| Dataplane V2 | GKE's Cilium dataplane enforces NetworkPolicy itself; without it, NetworkPolicy needs Calico's pods on the node. What it sees of the API server is the one contract item left to confirm ([network policy](#c-netpol)) |
| Private nodes, Cloud NAT, a VPC per run | No node has a public address; the registries, GitHub and Rekor are reached through NAT ([egress](#c-egress)). A VPC of the run's own is deleted with it, so a leftover can't hide in a shared one. The control plane may reach the nodes' webhook ports (8443, 9443), which GKE's own rules don't open |
| The control plane only through its DNS endpoint (PT-142) | No public IP endpoint (`enable_private_endpoint`): from outside the VPC the API server is reached only at its DNS name, where Google IAM checks each request before the API server sees it. GitHub's runners have no fixed address, so authorized networks couldn't close the IP endpoint; IAM can. `get_credentials` writes a context for the DNS endpoint (`--dns-endpoint`). The private IP endpoint stays, for the nodes and the control plane's webhook calls ([network policy](#c-netpol)). The run fails if the public IP answers |
| The pod range is kind's, 10.244.0.0/16 | An app's prod values trust the pod range as their proxy; the same range on both keeps them unchanged |
| Workload identity principals, no Google service accounts | The bucket grants `storage.objectUser` (and `legacyBucketReader`: Barman Cloud reads the bucket before it writes), and each secret `secretAccessor`, to Kubernetes service accounts directly (`principal://…/subject/ns/<ns>/sa/<ksa>`): nothing to annotate, no key, and CI needs no IAM role beyond the bucket's and the secrets' own ([bucket](#c-bucket), [secrets](#c-secrets)). A database's is its Cluster's service account; the restore drills', their whole namespace, as each scratch Cluster has its own name. Any granted database reaches the whole bucket, as on kind, where they share one key |
| The run's secrets are named by their remote keys, and their values made at create | `grafana-admin`: the ExternalSecrets' `remoteRef.key`s stay as they are, and each secret is readable by its own store's service account only. Terraform writes each value (`generated_secrets`: a random 24 characters per property, the secret's JSON), as `cluster.sh create` fills the Kubernetes store on kind. The values are never in the run's state (PT-141): each is ephemeral and reaches Secret Manager through the version's write-only `secret_data_wo`, and the run fails if `terraform state pull` shows one. Slack's token can't be made, so a run installs with `SLACK=0` |
| GKE's Gateway API and Ingress off, its logging and monitoring of the system only | Envoy Gateway ships and owns the Gateway API CRDs; the platform has its own Prometheus and logs |
| Everything named `platform-<run_id>` and labelled `run-id` | The reaper (PT-120) finds a failed run's leftovers by either; the VPC, subnet, router and firewall take no labels |

**A cloud run's steps, and the provider's hooks** (PT-152). `.github/workflows/cloud-run.yml`
is the run, the same steps for every cloud, called with a `provider` by one workflow per
cloud (`gke-e2e.yml`), which keeps what is that cloud's to decide: the schedule, the push
paths, the concurrency group and the issue. Its steps around Terraform are
`scripts/cloud-run.sh <provider> <step>`: `check`, `drill`, `drain`, `leftovers`, `reap`,
and for the workflow `env`, `backend`, `forget`, `private-control-plane`, `control-plane` and
`no-secret-in-state`. The canary drill (PT-304), the sample limit drill (PT-379) and a new app's
first deploy (PT-305) are scripts of their own, `scripts/canary-drill.sh`,
`scripts/sample-limit-drill.sh` and `scripts/cloud-new-app.sh`: nothing in them is a cloud's.
The drills don't wait on each other (PT-316): each runs once the cluster, the install
and (with apps) the apps' check passed, cleans up after itself when it fails, and the node
drill, the most disruptive, is last. A provider is two files, its hooks:

| Hook | GKE's |
| --- | --- |
| `.github/actions/setup-<provider>`: credentials and tools | Workload Identity Federation as CI's service account, `gcloud` with `gke-gcloud-auth-plugin`. The one step `cloud-run.yml` picks by provider (`uses` takes no expression) |
| `CLOUD_TF_ROOT`, `cloud_tf_backend <state_bucket> <run_id>` | `infra/gcp/gke`, its state under `gke/<run_id>` in the state bucket. Every root takes `state_bucket` and `run_id`, and what `CLOUD_ENV` adds |
| `CLOUD_WAIT_SCALE` | `2`: a new zonal control plane is resized under the platform's load |
| `CLOUD_ENV` (optional) | None: one more `NAME=value` for the run's Terraform, through `$GITHUB_ENV` |
| `CLOUD_TF_FORGET` (optional) | The node pool: forgotten from the state before `terraform destroy`, so it goes with its cluster instead of 3 to 4 minutes before it |
| `cloud_control_plane_public_ip`, `cloud_control_plane_status` | `gcloud container`: the public IP endpoint (PT-142), the resize still going |
| `CLOUD_SECRET_VERSION`, `CLOUD_SECRET_VALUE` | `google_secret_manager_secret_version`, `secret_data`: null when written write-only (PT-141) |
| `cloud_front_door_rules` | The `k8s*` firewall rules GKE made from the front door's source ranges |
| `cloud_bucket_has <url>` | `gcloud storage ls`: the drill's backups in the bucket |
| `cloud_leftovers <run_id> <since>`, `CLOUD_LEFTOVER_KINDS` | What carries the run's label, and what Kubernetes made since (a description naming a Kubernetes object) |
| `cloud_reap <cutoff>` | The reaper's listings and deletions, in GCP's dependency order |
| `CLOUD` | `GCP`, in messages |

The shell hooks are `scripts/cloud/<provider>.sh`, which `cloud-run.sh` sources. The
checks, the drill's waits and the drain are `kubectl` alone, the same on every cloud. A
second cloud is a second hooks file and setup action, never an `if` in the steps.

**The weekly run** (`gke-e2e.yml`, PT-120) is create, install, check, teardown, as CI:

| Choice | Why |
| --- | --- |
| kind e2e's checks, from one library | `scripts/lib/e2e-checks.sh` is what kind's e2e runs on its one app; the GKE run runs it on every namespace Argo CD deployed, through the Gateway's load balancer. A check changed once changes on both |
| The teardown runs whatever happened (`if: always()`), in a job of its own, Kubernetes' resources first | The job *Cloud run* is green or red once the checks and the drills are done; *Teardown* follows, from the run's state in the bucket, 11 to 16 minutes the verdict doesn't wait for. Terraform doesn't know what controllers made in GCP: the front door's load balancer and the PVCs' disks. `cloud-run.sh gke drain` stops Argo CD (nothing re-creates what goes), deletes the Gateways, the LoadBalancer Services and the namespaces with PVCs, and waits until no LoadBalancer Service and no PersistentVolume is left: their finalizers go only once GCP has deleted the load balancer or the disk. Then `terraform destroy` |
| A run ends by proving it left nothing | `cloud-run.sh gke leftovers` lists what carries the run's label, and what Kubernetes made since the run began, which carries none (a description naming a Kubernetes object). One run at a time, so "since" is this run's |
| A reaper by gcloud alone, after each run and every 3 hours | A run killed mid-way (runner lost, cancelled twice) never tears down. `gke-reaper.yml` deletes anything older than 3 hours that has a `run-id` label, was made by Kubernetes, or is named `platform-<run>` (the VPC takes no labels), in dependency order, then the runs' state; it starts when a run ends, the cron being a backstop for the slots GitHub drops (PT-203). Terraform isn't needed, and a half-written state can't stop it. A run's job times out after 2 hours, so a live run is never touched; the project holds nothing else that carries the label. It goes red when it deleted anything, so a missed teardown is never silent |
| A new app onboarded through GitHub and Slack, then deployed on the cloud (PT-305, PT-341) | The caller's job *Onboard a ztest- app* runs beside the cloud run, by `onboarding-e2e.yml`'s path: `new-app.py create` and `staging --no-merge`. That takes about 6 minutes; the cluster is ready for the app after about 30, so the run doesn't wait. `scripts/cloud-new-app.sh` then applies the app's project from its unmerged platform PR's branch, and a copy of the cluster's apps ApplicationSet that reads that branch. Argo CD renders the app as it would after the merge, from its own repo, with its own released image: the only kind the policies admit. The run fails unless it is Synced, Healthy and answers through the front door. The platform PR's `ci` isn't waited for: the weekly onboarding run proves that |
| The ztest token never meets a cloud's credentials (PT-341) | `ZTEST_GH_TOKEN` can create and delete the org's repos. It is the environment `ztest`'s, which admits main only; `SLACK_BOT_TOKEN` is the repository's. A cloud run's workflow has both only in its jobs *Onboard* and *Remove*, in steps' `env`. Those jobs have no `id-token` permission, so they can't sign in to a cloud, and `cloud-run.yml` is passed no secret. The two sides share only the run's ID: the app is `ztest-<yyyymmdd>-<run id><attempt>`, so no two runs, on either cloud or the onboarding run, share a name, and each removes only its own |
| `--local` where there are no ztest secrets | A PR's drill on kind, and a cloud run while `ZTEST_ONBOARDING` isn't `on`: `new-app.py --local`, nothing on GitHub. Two things then stand in for the app's repo: its image is the template's own release, as the app is named `app-template`, and its values files go into its Application inline. The rest of the Application is the apps ApplicationSet's as the cluster has it |
| A backup proven by restoring it (PT-137) | A run installs with `BACKUPS=1`: no SeaweedFS (the bucket is the run's), and the restore drills, which read the bucket by workload identity as the databases write it (`scripts/restore-db.sh` copies the source's `googleCredentials`). After the apps' checks, `cloud-run.sh gke drill` waits for the database canary's first base backup and WAL in the bucket, then runs its drill once (`drill-dbcanary-ops`, the CronJob Kyverno generated), and the run fails unless it passes. On kind the same drill runs daily, against SeaweedFS |
| A bad release stopped by its canary (PT-304) | `scripts/canary-drill.sh` ships oncall-drill v0.2.0 (`/` answers 500) as a canary over v0.1.0 and fails unless the analysis aborts it and every probe of stable answers. oncall-drill, not app-template: app-template has no release that answers errors, oncall-drill is the drills' app made from it. By digest, never its `main` (PT-241). In `oncall-drill-canary`, with Helm and no Argo CD: the profiles keep its staging off, and Argo CD would revert a hand-made release there |
| An upgrade in place, as prod's (PT-338) | Every other e2e installs onto an empty cluster, while prod is upgraded by each merge. The run installs the commit of its cloud's last green scheduled run (`gh run list --event schedule --status success`; a dispatch's `upgrade_from` instead) with that commit's own `cluster.sh`, from a worktree of it, after the run's own priority classes (the apps' chart pins come from `main`, and a pod naming a class the cluster lacks is refused; PT-380), then `scripts/upgrade-drill.sh` moves the `platform-bootstrap` Application's revision to the run's commit, which is all a merge changes, and nothing is re-installed. It asks shortly's `/readyz` through the front door every second meanwhile, and fails unless `scripts/platform-status.py` finds every Application from this repo on the commit, Synced and Healthy, within 20 minutes, and `/readyz` is never unanswered longer than the node drill's 30 s. The checks and the drills run after it, on the upgraded cluster, whatever it did. No green scheduled run, or apps off: the run's commit is installed fresh. What it adds to a run (the AWS budget is $15 a month) is measured on the first scheduled runs |
| A node lost mid-run, on an app that answers (PT-301) | Two nodes ([nodes](#c-nodes)); `scripts/node-drill.sh` fills the other node with `batch` pods (PT-380), then cordons and drains the one holding shortly-staging's database primary while asking shortly's `/readyz`, which pings the database, through the front door every second. The profiles give shortly-staging two pods and two database instances (`appValues`) and the front door two proxies (`frontDoorReplicas`). CloudNativePG switches over off a cordoned node to a replica on another node, and the drain waits on the primary's PodDisruptionBudget until it has. With the node still cordoned it asks Argo CD to sync shortly-staging, committing nothing, and waits up to 300 s for it to succeed (PT-302). The run fails if `/readyz` goes unanswered for more than 30 s in one stretch (seconds, not probes: a timed-out probe takes 3 s, a 503 takes 1 s; the switchovers that passed took 11 to 16 s, PT-316), no new ready primary 120 s after the cordon, a drain not done in 420 s, no sync, or no batch pod evicted; then the node is uncordoned. shortly, not app-template, which the cloud run doesn't deploy; its replica counts are the cluster's, not links' files |
| A rerun is a new run | Its ID is `gh-<run id>-<attempt>`: a rerun gets its own names, labels and state, never a half-destroyed one's. The attempt is the *Cloud run* job's: *Teardown* rerun alone takes that job's ID from its outputs, so it destroys the cluster that job made, and an empty state is red unless the run never got as far as making one (PT-395) |
| Dormant until the foundation exists, admitted only by name | Like `terraform-plan.yml`, it skips without the repository variables, and the provider admits it only from main and as listed in `ci_workflows` |
| A run's cost by its label, from the billing export | The budget sees only the month. Cloud Billing's detailed usage cost export (a BigQuery dataset the foundation makes) has each resource's cost by hour with its labels, so `scripts/gke-run-cost.sh` sums a run's by `run-id` and service, and adds what carries no label (Cloud NAT, the load balancer Kubernetes made) in the run's hours: the project holds only runs, one at a time, and the databases' copy, a fraction of a cent an hour. `gke-run-cost.yml` writes it weekly into its summary, two days after the run, since the export lags a day. CI may read that dataset and no other |
| Failures as an issue, and in Slack once there is a token | A red run opens "GKE e2e is red" (`scripts/run-issue.sh`). The bot token is in the laptop's Keychain and the cluster's store; once copied to the repository secret `SLACK_BOT_TOKEN`, `cloud-runs.yml` posts a red run to `#platform-alerts` too (PT-158, below) |
| Slots, not more push paths (PT-351) | What the run installs changes almost daily (150 commits in the 30 days to 2026-12-21, 131 of them outside the push paths), so starting a run on each such merge would be a run a day or more. A slot asks once whether anything installed is new since the last run and starts one run for all of it: a merge is proven within 3 days, and the count of runs is bounded by the calendar, not by the merges |
| A workflow of its own that dispatches the run, not more crons in `gke-e2e.yml` | A slot with nothing new must not look like a green scheduled run: the upgrade drill installs the last green scheduled run's commit first, `schedule-watch.py` reads the latest scheduled run, and EKS shares the Monday cron so both clouds run on one commit. A dispatch leaves all three reading Mondays only. `GITHUB_TOKEN` may start a `workflow_dispatch`, and the provider still sees `gke-e2e.yml` on main |
| Any run on main, green or red, counts as having included a commit | A red run already opened the issue; a slot repeating it on the same commit buys nothing. A cancelled or skipped run made no cluster and doesn't count |

**What a run costs**, measured from the billing export (`scripts/gke-run-cost.sh`, before
credits; the free trial's credits brought each to $0), for three green runs on 2026-12-03:

| Run | GKE fee | Compute (node, disks) | Network, no label (NAT, load balancer) | Total |
|---|---|---|---|---|
| `gh-47047999915-1` | $0.066 | $0.043 | $0.289 | $0.40 |
| `gh-47206244674-1` | $0.063 | $0.032 | $0.163 | $0.26 |
| `gh-47207232506-1` | $0.070 | $0.044 | $0.086 | $0.20 |

The labelled part is steady, about $0.11 a run: the cluster's fee (GKE's free tier is a
monthly credit, so it shows here) and the Spot node. The network varies, and it is an upper
bound: it is what carries no label in the run's hours, and the export counts by the hour,
so a run that shares an hour with another (all three did) is charged some of the other's
NAT and load balancer too. About $0.20 to $0.40 a run, under $2 a month weekly, well inside
the $10 budget. Storage, Secret Manager and logging rounded to $0.

With the drills and the second node, a green 51-minute run on 2026-12-22
(`gh-51010103296-1`) cost $0.34: $0.20 labelled, $0.15 network. The Wednesday and Friday
slots (PT-351, `gke-slots.yml`) add at most two runs a week, up to 10 in a month: about $3.40 a
month at most. The month is decided elsewhere: December 2026 to the 28th cost $17.55 before credits
(the billing export, 84 run IDs, $0.21 each), over the $10 budget, and of the 74 runs that
ended green or red 52 were started by merges to the run's own files, 19 by hand and 3 by
the schedule.

## The EKS run

`infra/aws/modules/eks` (PT-155, epic PT-136) is EKS's create step, as `modules/gke` is
GKE's; `infra/aws/eks/` is the root a run applies, reading the
[AWS foundation](#the-aws-foundation)'s outputs from its state and keeping its own under
`eks/<run_id>/`. Nothing here has run yet.

| Choice | Why |
| --- | --- |
| A VPC per run in two zones, the nodes in the first, private subnets behind one NAT gateway | EKS needs two zones for the control plane's network interfaces; an EBS volume lives in one zone, so the nodes do too: a drained node's volumes attach to the other. No node has a public address ([egress](#c-egress)). The public subnets hold the NAT gateway and, tagged for it, the AWS Load Balancer Controller's NLB |
| The VPC's range is kind's pod range, 10.244.0.0/16 | The VPC CNI gives pods addresses from the node's subnet, so the pods are in the range an app's values trust as their proxy, as on kind and GKE |
| Kubernetes 1.37, standard support only | GKE's minor ([Kubernetes](#c-kubernetes)). `upgrade_policy` keeps the cluster out of extended support, which bills six times the control plane's fee |
| Access entries, no `aws-auth` ConfigMap, no implicit admin for the creator | Cluster admin goes to CI's role and to the role of whoever applies, by name: the same entries whether CI or the laptop applies |
| Two on-demand `m6a.xlarge` in a managed node group, AL2023 | 4 vCPU and 16 GB each, as GKE's `e2-standard-4`; two for the node drill (PT-301). On-demand: the account's plan denies Spot ([AWS foundation](#the-aws-foundation)). A launch template tags the instance and its disk with `run-id`, which a node group's instances otherwise lack |
| Every add-on managed and pinned, EKS's unmanaged defaults off | VPC CNI with its network-policy agent on ([NetworkPolicy is enforced](#c-netpol-enforced)), kube-proxy, CoreDNS, the Pod Identity agent, and EBS CSI with its gp3 `WaitForFirstConsumer` default class and `run-id` on every volume ([default StorageClass](#c-storage)), acting as the foundation's `ebs-csi` role. The AWS Load Balancer Controller is a chart, not an add-on: the platform installs it from the module's `load_balancer_controller` values, acting as the foundation's `lbc` role, its documented policy vendored as released (PT-157). `gateway_service` tags what it makes with `run-id`, for the teardown and the reaper |
| Pod Identity associations to the foundation's roles, tagged secrets, a bucket named after the cluster | External Secrets' controller is associated with the foundation's `secret-broker` role, and each backup ServiceAccount with its `backups` role; each secret is tagged with its one store and the cluster, and the bucket is `<account_id>-platform-<run_id>-backups`, which is what those roles' conditions match ([secret backend](#c-secrets), [bucket](#c-bucket)). A restore drill's copies are named (`drill-<namespace>`): Pod Identity can't grant a whole namespace as GKE does. `tests/contract.tftest.hcl` fails if a secret is tagged for another store or an output goes |
| Generated secrets write-only, deleted at once | As on GKE (PT-141): `secret_string_wo`, nothing of the value in state. `recovery_window_in_days = 0`, so the next run can make the same name |

**The weekly pair** (PT-158). `eks-e2e.yml` calls `cloud-run.yml` with `provider: eks`, as
`gke-e2e.yml` does with `gke`: the same steps, the same checks and drills. EKS's hooks:

| Hook | EKS's |
| --- | --- |
| `.github/actions/setup-eks` | The foundation's CI role through GitHub's OIDC token, for two hours (a run job's limit), in `platform.yaml`'s `aws.region`. The runner's own `aws` and `kubectl` |
| `CLOUD_ENV`, `cloud_tf_backend` | `TF_VAR_region=<aws.region>` for the root's read of the foundation's state, and `-backend-config=region=<aws.region>` for its own |
| `cloud_drain_left <run_id>`, `CLOUD_DRAIN_KINDS` | What controllers made that AWS still has, which the drain also waits on: the Load Balancer Controller's NLBs, target groups and security groups (its tag `elbv2.k8s.aws/cluster=platform-<run>`), and EBS CSI's volumes (`run-id` and `CSIVolumeName`). A Service's finalizer can go before the controller's security groups do, and one left in the VPC makes `terraform destroy` hang. By ELB's and EC2's own APIs: the tagging API lists a deleted NLB for minutes |
| `cloud_leftovers <run_id> <since>` | Everything tagged `run-id=<run>`, service by service, what `cloud_drain_left` lists, and the backup bucket. No "since": unlike GKE's load balancers, everything of a run carries a tag |
| `cloud_reap <cutoff>` | Every run whose oldest timestamped resource (cluster, NAT gateway, volume, secret, bucket, state) is older than 3 hours, by the aws CLI: NLBs, node groups, cluster, target groups, instances, NAT gateway and address, volumes, launch template, secrets, bucket, then the VPC's network interfaces, security groups, gateway, subnets and route tables, and the state. A VPC has no creation time, so a run left with one is aged by its state |

| Choice | Why |
| --- | --- |
| Two callers, one per cloud, not a matrix | GCP's provider admits a token by its workflow file, so `gke-e2e.yml` stays as it is; each cloud keeps its own concurrency group, issue and reaper. The weekly schedule starts both on the same commit, and `cloud-runs.yml` (on `workflow_run`) puts both clouds' runs on a commit side by side (`scripts/cloud-pair.sh`) |
| A red run or reaping in Slack, once there is a token | `cloud-runs.yml` posts to `#platform-alerts` as the Alertmanager bot when a cloud run or a reaper is red (`scripts/ci-slack.sh`), from the repository secret `SLACK_BOT_TOKEN`. Without it, the issues are the record, as before |
| Weekly on the GKE run's cron, and on a merge that changes it | The same cron starts both clouds on the same commit. Until the manual install (PT-157) was done, both the run and the reaper were dispatch only: its laptop cluster shared the account, tagged `run-id`, and lived longer than 3 hours |

**What the two runs prove, and what they don't.** Green on both on one commit: the same
install, apps, checks, canary drill and restore drill pass unchanged on two clouds, and the only
differences are the create step, a profile and the hooks. They don't prove:

- **The control plane's endpoint.** GKE's is reached only through its IAM-checked DNS
  endpoint (PT-142); EKS's public endpoint answers anyone and checks access entries only
  once reached ([cluster contract](#cluster-contract), "A gap EKS doesn't close"). The EKS
  run has no such check to fail.
- **Another region or zone.** Each run is one region (AWS: us-east-2, the project's only
  one) and its nodes one zone; nothing is tested across them.
- **Another architecture.** amd64 nodes on each (`e2-standard-4`, `m6a.xlarge`): the
  platform's and the apps' arm64 images are never pulled.

## Checks

What a schema can check, kubeconform checks on every manifest and on the platform chart
rendered three ways, for the [Kubernetes floor and the next minor](#c-kubernetes); pluto
fails on an API the next minor removes. What it can't, `tests/` does: pinning, namespaces and labels, ports,
policy verdicts, the deploy gate, alert routes. The chart has its goldens and a release
rehearsal against a throwaway registry on every PR. The GKE module (`infra/gcp/modules/gke`)
has `terraform test` files on mocked providers: its inputs' validation, the outputs install
reads and their shape, and its grants (backups, each secret to its own store), in seconds
and offline, where the weekly GKE run takes most of an hour. One job, `ci`, needs all the others and
is the only required check, so jobs can be split or renamed without a ruleset change. One job
follows it, `report`: after a push run on main it opens or closes the issue "CI is red on
main", and isn't a check (PT-339).

What this repo can't check is an app running on a new platform: the kind end-to-end test
is in the app's repo, against the platform commit it pins.

## Known limitations

- Local kind only, so far the one implementation of the [Cluster contract](#cluster-contract). The values under `deploy/kind/` and the cluster's name (`shortly`) still
  carry the first app's name.
- Both policies decide at admission: a policy change doesn't evict running pods. A pod
  either now refuses raises `RunningPodFailsPolicy` (a ticket), from its background
  report; for the provenance policy, an image whose attestation stops verifying is found
  within 6 hours. In kind
  the allowlist admits the app's own `:dev`/`:e2e` build, which nothing verifies
  ([egress](#c-egress)).
- The bucket runs beside the kind node, on the same laptop: what the databases wrote since
  the last hourly copy (PT-350) goes with the laptop's disk, or everything until the copy is
  turned on ([RUNBOOK](RUNBOOK.md#the-backup-copy)). No NetworkPolicy reaches a container outside
  the cluster, so any pod can connect to it, and every app's database shares one bucket
  identity: the keys are the only guard.
- The secret store is Kubernetes Secrets in one namespace: whoever may read Secrets there
  reads every platform and app secret.
- One replica of each Argo CD component. People sign in to Argo CD and Grafana through GitHub
  only once the owner has loaded both OAuth apps ([RUNBOOK](RUNBOOK.md#signing-in-to-the-tools));
  until then, and on a cloud run, there is only the shared admin login. The tools' listener has
  no login of its own (Prometheus, Alertmanager and, on kind, Headlamp are open) and is bound
  to 127.0.0.1.
- Argo Rollouts' Gateway API plugin is alpha. Canary analysis judges synthetic traffic
  against absolute thresholds.
