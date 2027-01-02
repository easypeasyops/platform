# Platform runbook

How to operate the platform's own parts. An app's runbook is in its repo. Alert
`runbook_url`s that point into this file name a heading below (`tests/test_alerting.py`
checks they exist).

## Local cluster operations

The cluster is one kind cluster, `shortly` (context `kind-shortly`), and it is disposable:
`scripts/cluster.sh up`, from a checkout of this repo, rebuilds it from nothing in a few
minutes. It needs Docker Desktop running, and `brew install kind kubectl helm` (Helm 4 or
newer; `scripts/install-prereqs.sh` installs them).

| Task | Command |
| --- | --- |
| Create or repair (idempotent) | `scripts/cluster.sh up` |
| Tear down everything but the backups | `scripts/cluster.sh down` (the backups too: `--purge-backups`); the next `up` brings each app database back from them |
| Only the kind cluster and its front door, or only the platform and the apps on a cluster that's already there | `scripts/cluster.sh create`; `scripts/cluster.sh install` (the current kube context, or `CONTEXT=<name>`). `up` is the two in a row |
| After the laptop slept (CronJobs late, gaps in Grafana) | Nothing: the wake watch runs `scripts/cluster.sh wake` by itself (After the laptop slept, below). By hand, the same command. To stop the sleep while plugged in: `caffeinate -s` in a spare terminal |
| Try a platform change before merging it | Push the branch, then `PLATFORM_REVISION=$(git rev-parse HEAD) scripts/cluster.sh up`; `scripts/cluster.sh up` (back to `main`) when done |
| Without the monitoring stack and the logs (saves about 1 GB of RAM) | `MONITORING=0 scripts/cluster.sh up`, on a fresh cluster: switching it off later removes the Applications but leaves their resources running, by design |
| Without Kyverno and the admission policies | `POLICIES=0 scripts/cluster.sh up` |
| Without the backup bucket (the databases can't archive) | `BACKUPS=0 scripts/cluster.sh up` |
| Without Slack (alerts stay in Alertmanager) | `SLACK=0 scripts/cluster.sh up`. With Slack on (the default), `up` fails at the end when there is no bot token (Slack alerts) |
| Without the apps' Applications (an app's e2e deploys itself) | `ARGOCD_APPS=0 scripts/cluster.sh up` |
| Without the front door (ports 8080 and 8090 left free) | `FRONT_DOOR=0 scripts/cluster.sh up`; then port-forward by hand, e.g. `kubectl -n monitoring port-forward svc/grafana 3000:80` |
| Platform state | `kubectl -n argocd get applications -l app.kubernetes.io/part-of=platform`, or the Argo CD UI |
| Every app's state | `kubectl -n argocd get applications` (`<app>-<env>`) |
| Argo CD UI | http://argocd.localhost:8090, with GitHub where it is on (Signing in to the tools). Break glass: user `admin`; password: `security find-generic-password -s easypeasyops-argocd-admin -w`, the same after every rebuild (PT-204). Without Keychain (Linux): `kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' \| base64 -d` |
| Grafana | http://grafana.localhost:8090, with GitHub where it is on (Signing in to the tools). Break glass: user `admin`; password: `security find-generic-password -s easypeasyops-grafana-admin -w`, the same after every rebuild (PT-204). Without Keychain (Linux): `kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' \| base64 -d` |
| Grafana, read only (mcp-grafana, other tools) | The same address, user `viewer` (Viewer role: reads dashboards, can't edit); password: `security find-generic-password -s easypeasyops-grafana-viewer -w`. The `grafana-viewer` container in Grafana's pod makes the user at every start (PT-345); `cluster.sh create` writes the password, and `up` or `install` turns the viewer on where the store has it. The laptop's `~/.local/bin/mcp-grafana-kind` logs in with it |
| Prometheus UI (targets, rules, alerts) | http://prometheus.localhost:8090 |
| Alertmanager UI (routing, silences) | http://alertmanager.localhost:8090 |
| The cluster's objects and how they connect (Headlamp) | http://headlamp.localhost:8090, no login, read only (Headlamp) |
| Alerts firing now (read only) | `scripts/alerts-firing.sh [<namespace>]` (Slack alerts) |
| Admission policies and their state | `kubectl get imagevalidatingpolicy,validatingpolicy`; reports: `kubectl get policyreport -A` |

**What `cluster.sh up` does.** Two steps, which also run on their own. `create` is what only
kind needs: the kind cluster, its LoadBalancer implementation (cloud-provider-kind, a
container beside the node: `docker logs shortly-cloud-provider-kind`) and the front door's
forwarders. `install` is the same on any
cluster, and works on the current kube context (or `CONTEXT`). On a fresh cluster it installs Argo CD with Helm (pinned by version and digest
with the platform's other charts, `charts.argocd` in `deploy/argocd/platform/values.yaml`; values in `deploy/kind/argocd-values.yaml`).
From then on Argo CD's own `argocd` Application owns it, from the same pin and values file,
and `cluster.sh` removes Helm's release records: a merged change to either reaches the
cluster within a minute, and a later `up` leaves Argo CD to that Application (Argo CD broke
itself, below, when it can't). It
applies the platform's AppProject and `platform-bootstrap` (`deploy/argocd/platform-bootstrap.yaml`,
with the node's architecture and `PLATFORM_REVISION`, default `main`), which renders the root
Application `platform` from git (`deploy/argocd/root/`, so a merged change to the root lands
without an `up`), and waits until every
platform Application is Synced and Healthy, the Gateway is programmed and the policies are
ready. If a CRD is newer than Argo CD's application controller, it restarts the controller
once and hard-refreshes the apps' Applications: the controller's list of API types, which
the service chart renders against, can miss a CRD that arrived in the first burst (A canary
with no analysis, below). Then it applies the apps root, whose ApplicationSet makes
one Application per `apps/<app>/envs/<env>.yaml`, and checks that every canary that should
run analysis does (`scripts/check-canary-analysis.py`). It makes no secret and no app namespace:
the secrets come from the store (Platform secrets, below), and each app's Application
creates its namespace. The one exception is a database the bucket holds backups of that the
cluster doesn't have yet, as after `down`. Before the apps root, `up` moves its folder
aside, then creates its namespace and its Cluster, bootstrapped from those backups (The
backup bucket, A rebuilt cluster's databases, below). The app's Application then adopts it.
From then on git decides what runs: a merged change reaches the
cluster within a minute. `scripts/platform-status.py <merge sha>` says when it has: it
exits 0 once every Application with a source from this repo has synced that commit (or a
later one) and is Synced and Healthy, and otherwise prints the ones that aren't and exits 1
(read only; `KUBE_CONTEXT` picks the cluster). For an app environment's deploy, its pods
and its chart, `scripts/app-status.sh <app>-<env>`.

**The CI node's CPU budget.** An app's kind e2e (links' "kind e2e (platform)") runs the
whole platform and the app on one GitHub runner: 4000m CPU allocatable. The scheduler places
a pod only where its CPU *request* fits, and prod's canary needs room for 2 old and 2 new
pods. The e2e runs them at 400m each (links #171; prod's real request is 500m). So the
platform may request 905m in all: 4000m, less kind's own pods (950m: the API server,
controller manager, scheduler, etcd, kindnet, CoreDNS), less shortly at its canary's peak
(1645m), less 500m left free, room for one more app pod. `tests/test_cpu_budget.py` renders
what the e2e installs and fails a PR that goes over, with each component's request in the
message (PT-71). links' e2e prints the node's allocated CPU after that canary on every run.
To stay inside it, don't raise the budget: set a request to the component's peak use plus a
margin, or lower another to make room. Peak use, a 5-minute rate over the last day, from
Prometheus on the laptop:
`max_over_time(sum by (namespace, container) (rate(container_cpu_usage_seconds_total{container!=""}[5m]))[1d:1m])`.
A request reserves CPU for scheduling; it doesn't cap use (there are no CPU limits, except
on Kyverno's reports controller): a lower one throttles nothing, and only shrinks the pod's
share when the node's CPU is busy. Without the room the e2e fails on the app's lock PR, not
here: the canary's last pod stays Pending, `0/1 nodes are available: 1 Insufficient cpu`
(links #169, 10m free).

Argo CD installs the platform from `deploy/argocd/platform/` in sync waves:

- **Wave -2:** the platform's AppProject (`platform-project`): what the children may deploy;
  the priority classes.
- **Wave -1:** External Secrets, cert-manager.
- **Wave 0:** the secret store, CloudNativePG and its Barman Cloud plugin, metrics-server,
  Envoy Gateway, the Gateway and the tool routes, Argo Rollouts, kube-prometheus-stack,
  node-exporter, VictoriaLogs and the log collector, Kyverno, the backup bucket.
- **Wave 1:** the Kyverno policies, and the alerts on Argo CD, on the log pipeline, on
  External Secrets and on cert-manager.

On a fresh cluster the waves overlap: a child that has never synced doesn't hold its wave,
and what orders them is each child's sync retry (every 5 s, doubling to 30 s).

### Node memory

Docker Desktop's 12 GB setting gives the node 11902Mi (10 GB until PT-121,
when the platform no longer fitted), and the node needs about 3 GiB of it free. The danger is swap, not running out: the VM swaps to a file on the
disk that holds etcd's data, so a burst (several syncs in a row, `cluster.sh up`, a local test
run) that reads swapped-out memory back stalls etcd, and kube-scheduler and
kube-controller-manager lose their leases and restart. On 2026-11-18 that happened with 2.2
GiB still available, at 13–17 MB/s of swap-in (PT-104). Signs: `docker exec
shortly-control-plane vmstat 1 5` (the `si` column, KiB/s) and `cat /proc/pressure/io` in the
node. What the cluster holds, by namespace: `sum by (namespace) (max by
(namespace,pod,container) (container_memory_rss{container!=""}))` in Prometheus (the `max`
drops restarted containers' leftover series). Cut first what nothing needs: an app that only
proved a template (java-hello, PT-104), a sidecar that does a one-off job. Changing Docker
Desktop's memory restarts the VM and the whole cluster with it. The Go processes hold far
more than their live heap unless capped: Argo CD's controller has `GOMEMLIMIT=768MiB`
(`deploy/kind/argocd-values.yaml`), Grafana `256MiB`
(`deploy/kind/monitoring-values.yaml`). The biggest holder is the API server, so
`deploy/kind/cluster.yaml` caps its Go heap with
`GOMEMLIMIT=1536MiB` (uncapped, it held 1.8 GiB for a 0.8 GiB live heap). Too tight a cap costs
CPU instead: at 1280MiB, kube-prometheus-stack 96's CRDs took it over the cap on 2026-12-28, and
collecting garbage held it at 4.5 cores, not 0.4, until the cap was raised. Sign:
`rate(go_gc_duration_seconds_count{job="apiserver"}[3m])` above 1, with few requests;
`KubeAPIServerGarbageCollecting` (below) fires on it. The cap
applies when the cluster is created. To give an older cluster the same, let the kubelet restart the API server from its
edited manifest (the API is away for under a minute):
`docker exec shortly-control-plane sed -i '/^    image: registry.k8s.io\/kube-apiserver/i\    env:\n    - name: GOMEMLIMIT\n      value: 1536MiB' /etc/kubernetes/manifests/kube-apiserver.yaml`
(where it has a cap already, change its value there).
How free the node is: `docker exec shortly-control-plane free -m` (`available`).

The Mac can run out of memory while the node has plenty (PT-423). The VM holds about 11 GB of
the Mac's 16 GB, and when other apps need the rest, macOS appears to compress and swap out the
VM's own memory; reading it back stalls every pod at once. On 2026-12-31 at 16:15 the display
came on after an idle spell, and 14 seconds later kube-controller-manager and kube-scheduler
lost their leases: load went from 0.7 to 77 with 3.6 GB available in the node. Signs:

- On the Mac: `sysctl vm.swapusage` nearly full (7.1 of 8 GB then), and `sysctl
  kern.memorystatus_vm_pressure_level` above 1.
- In Prometheus: `sum(rate(node_cpu_seconds_total[2m]))`, every mode added up, falls well below
  the VM's 7 cores (to 4.2 then, and 1.6 at 01:41 that day), while
  `rate(node_vmstat_pswpin[2m]) * 4096` stays under 1 MB/s. Swap-in well above that is the
  VM's own swap, above.

It passes by itself. Quit apps on the Mac (`top -l 1 -o mem -n 15` lists the largest), not pods.

`tests/test_memory_budget.py` (PT-107, PT-121) renders what the platform installs, as the CPU
budget test does, and fails a PR when the platform's summed memory requests pass what the node
leaves it with 3 GiB free, or its summed limits pass 120% of the node (14282Mi). The requests
budget is derived from the node: 11902 - 3072 free - 2129 kind's own pods' peak (since the API
server's GOMEMLIMIT, metrics-server left out) - 1280 the apps' 7-day peak = 5421Mi. On
2026-11-19 the platform requested 5264Mi and peaked at 4875Mi (7 days). Each component's figure
is in the failure message. A request is the component's median working set over 2 days plus
10%, rounded up to 8Mi: the requests then add up to about the platform's real peak, where each
container's own peak, summed, would count spikes that never coincide. The median, from
Prometheus: `max by (namespace,container) (quantile_over_time(0.5,
container_memory_working_set_bytes{container!=""}[2d]))`. To stay inside the budget, don't raise
it: size the new request that way, or lower another to make room. A new peak for kind's own pods
or the apps, or another VM size, changes the test's constants, each measured as the test says.

| Alert | Means | First look |
| --- | --- | --- |
| `KubeAPIServerGarbageCollecting` (warning, #platform-alerts) | The API server has collected garbage more than once a second for 3 minutes (normal: under 0.9): its memory cap is probably too close to its live heap, and the node's CPU goes on staying under it. Everything that asks the API server gets slow. A laptop sleep doesn't hold it back: a sleep can't raise the rate | Its live heap, `min_over_time(go_memstats_heap_alloc_bytes{job="apiserver"}[30m])`, against the cap, `go_gc_gomemlimit_bytes{job="apiserver"}`. Near it: raise the cap with the command above, by hand, and in `deploy/kind/cluster.yaml`. What grew: a merge that added CRDs, or a client listing everything |

### Another run holds the lock

`up`, `create`, `install`, `wake` and `down` run one at a time on the Mac (PT-308): two
rebuilds that overlapped once left the backups moved aside and not restored (PT-205). Each
takes a lock, the directory `~/.local/state/easypeasyops/cluster.lock` with the holder's
`pid` and `subcommand`, and releases it when it ends, on failure or Ctrl-C too. A second run
exits 1 at once and changes nothing:

```
cluster.sh: another run holds the lock .../cluster.lock: PID 4242 (up). Wait for it to finish
```

That run is still going: wait for it (`ps -p 4242 -o command=`). A lock whose PID no longer
runs (a run killed with `kill -9`, a crash) is stale: the next run says "taking over a stale
lock" and goes on, so a killed run needs no cleanup. Remove it by hand
(`rm -rf ~/.local/state/easypeasyops/cluster.lock`) only when `pgrep -fl cluster.sh` shows no
run: when its PID now belongs to something else, or the message shows `PID ?` (a run died
between taking the lock and writing its PID). The lock is per Mac: CI's and the cloud runs'
clusters aren't covered.

### After the laptop slept

A sleeping Mac pauses Docker's VM, and the CronJob controller only counts time while it runs,
so after a sleep CronJobs come late until `scripts/cluster.sh wake` restarts it. That runs by
itself (PT-306): `scripts/wake-watch.py`, the launchd agent `com.easypeasyops.wake`, runs every
minute and at a wake. When the wall clock moved more than 5 minutes past the Mac's awake clock
(`CLOCK_UPTIME_RAW`, which stops in a sleep) since its last run, it runs `cluster.sh wake` once,
from the main checkout. It does nothing while the cluster is down, waits while Docker isn't
answering yet or while another `cluster.sh` step or `kind-e2e.sh` runs (a Docker-backed test
in another session isn't seen: the wake restarts one container), and tries a failing wake 3 times. A wake
fails when it doesn't see kube-controller-manager's restart count rise with the pod ready
within 2 minutes ("FAIL: kube-controller-manager's restart wasn't seen", PT-330). It runs `cluster.sh wake` on a copy of
`~/.kube/config`, so your current kube context stays as it was.

**Install**, or update after a change to the script or `scripts/wake-watch.plist`
(idempotent; it copies the script to `~/.local/share/easypeasyops/`; `--dry-run` prints the
plist instead):

```sh
scripts/install-wake-watch.sh
```

**Check** it: its log, `~/Library/Logs/easypeasyops/wake.log`, has a line per wake ("the
laptop slept N minutes", `cluster.sh wake`'s own lines, "done") and nothing else, but for
"... is damaged (...): starting fresh" when its state file was (a write cut off before PT-331
made it atomic, or a hand edit): the next sleep wakes as usual, nothing to remove by hand;
`launchctl print gui/$(id -u)/com.easypeasyops.wake | grep -E 'state|runs|last exit'`.
**Stop** it: `launchctl bootout gui/$(id -u)/com.easypeasyops.wake`; for good, also
`rm ~/Library/LaunchAgents/com.easypeasyops.wake.plist`.

## Signing in to the tools

People sign in to Argo CD and Grafana with their own GitHub accounts (PT-382) once the steps
below are done; until then both have the admin login only. Who may do what is in
[DESIGN](DESIGN.md#signing-in-to-the-tools): the org's team `github.adminTeam` in
`platform.yaml` (`platform-admins`) is admin in both, everyone else in the org may read, and
nobody outside the org gets in.

**Turn it on, once.** As an owner of the GitHub org, in this order:

1. **The team first.** On the org's page, Teams, New team, named exactly `platform-admins`; add
   yourself. By default any member may create a team: with the login on and no such team,
   whoever made it would be admin.
2. **Two OAuth apps.** On the org's page, Settings, Developer settings, OAuth apps, New OAuth
   App. Leave Enable Device Flow off, and don't allow wildcards in the callback URL.

   | Application name | Homepage URL | Authorization callback URL |
   | --- | --- | --- |
   | `Argo CD (laptop)` | `http://argocd.localhost:8090` | `http://argocd.localhost:8090/api/dex/callback` |
   | `Grafana (laptop)` | `http://grafana.localhost:8090` | `http://grafana.localhost:8090/login/github` |

3. **Their keys.** On each app's page, Generate a new client secret (GitHub shows it once), then
   give the loader the Client ID and the secret when it asks. It saves them in Keychain and
   prints neither:

   ```bash
   scripts/load-github-login.sh argocd
   scripts/load-github-login.sh grafana
   scripts/cluster.sh up        # copies both into the store and turns the login on
   ```

4. **Check.** Sign in to each with GitHub: Argo CD's User Info lists `<org>:platform-admins`,
   and Grafana's profile says Admin. Then someone in the org but not in the team: they see
   Applications without a working Sync, and are a Viewer in Grafana. Someone outside the org is
   refused.

**Add a person:** invite them to the GitHub org (they may read); for admin, add them to the
team too. They sign in again for a new role to count.

**Remove a person:** take them out of the team or the org. What they had lasts until their
session ends, at most 24 hours. To end every session now (everyone signs in again):

```bash
kubectl -n argocd rollout restart deploy/argocd-dex-server deploy/argocd-server
kubectl -n monitoring rollout restart deploy/grafana
```

An admin can also have made tokens, which outlive the session. Grafana's go with that restart
(its database is an emptyDir). Argo CD's are in the AppProjects' roles, where git has none: this
lists them, and the project's page in Argo CD (Settings, Projects, Roles) removes one.

```bash
kubectl -n argocd get appprojects -o custom-columns='PROJECT:.metadata.name,ROLES:.spec.roles[*].name'
```

**The admin logins are for break glass:** GitHub is down, the login is broken, nobody in the
team can sign in, or a Grafana server setting is needed. They always work, and their passwords
are where they were (Local cluster operations). Used by hand, they leave only `admin` in the
logs, so say on the ticket who used one and why. If one was shared or leaked, rotate it
(Platform secrets).

**Rotate a client secret** (it leaked; they don't expire). On the app's page, generate a new one,
load it, check a sign-in, then delete the old one there. For Grafana, use its names and restart
it, as it reads the secret at start; Argo CD takes the new one without a restart:

```bash
scripts/load-github-login.sh argocd          # or grafana
scripts/cluster.sh up
kubectl -n argocd annotate externalsecret argocd-github-login force-sync=$(date +%s) --overwrite
# Grafana:
kubectl -n monitoring annotate externalsecret grafana-github-login force-sync=$(date +%s) --overwrite
kubectl -n monitoring rollout restart deploy/grafana
```

**A sign-in fails:**

| You see | Do |
| --- | --- |
| No GitHub button | The login is off: `up` turns it on only with both tools' keys in the store. `kubectl -n secret-store get secret argocd-github-login grafana-github-login` |
| GitHub: the `redirect_uri` is not associated with this application | The app's callback URL isn't the table's, to the letter |
| GitHub answers 404, or `incorrect_client_credentials` | The Client ID or the secret is wrong, or its copy is missing: `kubectl -n argocd get secret argocd-github-login`, `kubectl -n monitoring get secret grafana-github-login` (Grafana's ExternalSecret is Ready even when the store has nothing). Load it again, as in the rotation above |
| Argo CD: `Failed to query provider` | Dex isn't answering: `kubectl -n argocd logs deploy/argocd-dex-server` |
| Signed in, but not an admin | Not in the team at sign-in, or the team's slug isn't `github.adminTeam`. Sign out and in again |

**Turn it off:** delete the keys from Keychain and the store, then `up`:

```bash
for tool in argocd grafana; do
  security delete-generic-password -s "easypeasyops-app-env.$tool-github-login.0"
  kubectl -n secret-store delete secret "$tool-github-login"
done
scripts/cluster.sh up
# What the removed `github-login` Application leaves: Argo CD's copy, and its store's reader
kubectl -n argocd delete externalsecret argocd-github-login
kubectl delete clustersecretstore argocd-github-login
kubectl -n secret-store delete rolebinding,role,serviceaccount argocd-github-login
```

## GitHub in Grafana

With `components.grafanaGithub` (PT-397), Grafana has a data source `GitHub` (uid `github`):
the org's workflows, their runs and a commit's check runs, read with a GitHub App's key. Off, which is the default, Grafana has neither the plugin nor the data source. What it
can't show: a job's history over time (the plugin lists jobs for one commit, branch or tag
only, as check runs).

**Turn it on, once.** As an owner of the GitHub org:

1. **The GitHub App.** On the org's page, Settings, Developer settings, GitHub Apps, New
   GitHub App: any name (`<org>-grafana`), any homepage URL, Webhook not active. Repository
   permissions, read-only, these three and no more: Actions, Checks, Metadata. "Only on this
   account". Then Install App, on the org, All repositories. Anyone who can open Grafana can
   query with it, so a wider permission (Contents, say) hands that to every viewer.
2. **Its key.** On the app's page, note the App ID and Generate a private key (a `.pem`
   downloads). The installation ID is the number at the end of the installation's page
   address (Settings, GitHub Apps, Installed GitHub Apps, Configure). Give the loader the
   file; it asks for the two IDs, saves all three in Keychain and never prints the key:

   ```bash
   scripts/load-grafana-github-app.sh ~/Downloads/<app>.<date>.private-key.pem
   scripts/cluster.sh up
   ```

   `up` copies them into the store and, with all three there, turns the component on. Then
   delete the `.pem`. The key doesn't expire: nothing for [Expiries](#expiries).
3. **Check.** Grafana, Connections, Data sources, GitHub, Test: "Data source is working".

**The CI dashboard** (http://grafana.localhost:8090/d/ci, `files/ci-dashboard.json` in
`deploy/argocd/platform`; it ships with the component). Pick a Repository, and type a
Workflow (the last part of its path, `ci.yml`; the Workflows panel lists them) and a Branch
(empty: every branch's runs, and no jobs). It shows the workflow's runs in the time range: how they ended (the
share of success is the pass rate), each run's duration, GitHub's own totals (mean, 95th
percentile, longest), and the jobs of the branch's newest commit, slowest first. Every view
asks GitHub, 100 runs a page: it opens on two days and doesn't refresh by itself, so widen
the range only as far as you need.

**A new key** (it leaked, or the app was made again): the two commands above again, then
restart Grafana, which reads the key at start:

```bash
kubectl -n monitoring annotate externalsecret grafana-github-app force-sync=$(date +%s) --overwrite
kubectl -n monitoring rollout restart deploy/grafana
```

| You see | Do |
| --- | --- |
| No GitHub data source | The component is off: `up` turns it on only with the three keys in the store. `kubectl -n secret-store get secret grafana-github-app` |
| Test: 401, or "could not refresh installation id" | A wrong App ID, installation ID or key, or the app isn't installed on the org: load them again |
| A repository's runs are empty | The app isn't installed on that repository, or lacks Actions: read |

**Turn it off:** delete the keys from Keychain (in pieces `.0`, `.1`, ...) and the store,
then `up`:

```bash
i=0; while security delete-generic-password -s "easypeasyops-app-env.grafana-github-app.$i" >/dev/null 2>&1; do i=$((i+1)); done
kubectl -n secret-store delete secret grafana-github-app
scripts/cluster.sh up
```

## An agent's access to the cluster

An AI agent (Claude, through an MCP server on the laptop) reads the cluster as the
ServiceAccount `agent-access/agent`, never with the admin kubeconfig. What it may do is
`deploy/platform/agent-access/agent-access.yaml`: get, list and watch on the core group's
resources by name (no Secrets) and on every other group the platform runs. No exec, no
port-forward, no proxy, no token minting, no writes. `tests/test_agent_access.py` keeps it
so: widening it is a reviewed PR. Changes still go through git and Argo CD.

Once, after Argo CD has synced the `agent-access` Application:

```bash
scripts/agent-kubeconfig.sh        # writes ~/.kube/agent.yaml, then checks it reads pods and not Secrets
```

The file holds no token: each time the MCP server needs one it runs
`scripts/agent-kubeconfig.sh token`, which mints a one-hour token through your own context. It
does hold the API server's address, whose host port a Docker Desktop restart or a `cluster.sh
up` can move (`connection refused` on the old port, seen 2026-12-12), and the script's path,
which breaks when this checkout moves: run the script again then. The on-call check runs it
before each of its runs.

Then give the server its settings in `~/.kube/agent-mcp.toml` (it takes them from a TOML
file, not flags):

```toml
read_only = true
toolsets = ["core", "config"]
```

add the server to the Claude desktop app (Settings, Developer, Edit Config,
`claude_desktop_config.json`), and restart the app:

```json
{
  "mcpServers": {
    "kubernetes": {
      "command": "npx",
      "args": ["-y", "kubernetes-mcp-server@0.2.0", "--config", "/Users/<you>/.kube/agent-mcp.toml"],
      "env": {
        "KUBECONFIG": "/Users/<you>/.kube/agent.yaml",
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin"
      }
    }
  }
}
```

`read_only` hides the tools that write; the role is what refuses them. `PATH` is there
because the app starts servers without your shell's, and the token step needs `kubectl`.
Not the app's Extensions directory's Kubernetes server: it reads `~/.kube/config`, the
admin one, and has tools that write.

For Claude Code in this checkout, the same server, kept out of git:

```bash
claude mcp add --scope local kubernetes -e KUBECONFIG=$HOME/.kube/agent.yaml \
  -e PATH=/opt/homebrew/bin:/usr/bin:/bin \
  -- npx -y kubernetes-mcp-server@0.2.0 --config $HOME/.kube/agent-mcp.toml
```

0.2.0 with this config lists 14 tools, every one marked read-only (checked 2026-12-19).

**It answers 403**: the role doesn't grant that. Check with
`KUBECONFIG=~/.kube/agent.yaml kubectl auth can-i <verb> <resource> -A`; if the agent should
read it, add it to the role in a PR (Headlamp's visitors, who don't log in, then read it too:
Headlamp). **It answers 401 or "getting credentials"**: the token
step failed. Run `scripts/agent-kubeconfig.sh token` yourself: the cluster is down, or
`agent-access` isn't synced (`kubectl -n argocd get application agent-access`). **To take
the access away**: remove the server from the app's config; to revoke it for every client,
delete `agent-access` from the platform in a PR (Headlamp reads through the same role).

## Headlamp

http://headlamp.localhost:8090 shows the cluster's objects in a browser; its **Map** groups
them by namespace, node or instance and draws how they connect (a Service to its pods, a pod
to its node). The `headlamp` Application: the upstream chart with
`deploy/kind/headlamp-values.yaml`, plus `deploy/kind/headlamp.yaml` and its route. On kind
only (`components.headlamp`; the gke and eks profiles turn it off).

**Who sees what.** There is no login: whoever reaches the tools listener (the laptop's
127.0.0.1:8090, nothing wider) acts as the ServiceAccount `headlamp/headlamp`, which is bound to `agent-read`, the
role an agent reads with (An agent's access to the cluster). So everything but Secrets,
pods' logs and ConfigMaps included, and no change at all: Headlamp shows its edit, delete,
scale and terminal buttons, and the API server answers 403. Installing Helm releases, the
Service proxy and plugins are off in its values. Check what the account may do:

```bash
kubectl auth can-i get secrets -A --as system:serviceaccount:headlamp:headlamp    # no
kubectl auth can-i create pods -A --as system:serviceaccount:headlamp:headlamp    # no
kubectl auth can-i list pods -A --as system:serviceaccount:headlamp:headlamp      # yes
```

**The page is empty or says it can't reach the cluster**: the pod may talk to the API server
only (its NetworkPolicy); `kubectl -n headlamp logs deploy/headlamp` names what it was
refused. **To turn it off**: a PR that sets `replicaCount: 0` in
`deploy/kind/headlamp-values.yaml` stops the pod on merge. Setting `components.headlamp:
false` alone removes the Application and its probe but leaves the pod running (children are
orphaned, by design): do it after, then `kubectl delete namespace headlamp` and
`kubectl delete clusterrolebinding headlamp`.

## On-call agent

<!-- PT-227: the scheduled check. PT-228 (allowlist), PT-229 (brakes), PT-232 (the drill) and PT-14 add their own subsections. -->
### The scheduled check (PT-227)

`scripts/oncall-check.py`, a launchd job every 5 minutes, reads servicemonitor's
`/api/problems` with no model deciding (its only model run of its own closes a ticket,
PT-252, below). It starts headless Claude (the `platform-devops-engineer`
agent, the brief `scripts/oncall/brief.md`, the tools in `scripts/oncall/allowed-tools.txt`,
kubeconfig `~/.kube/agent.yaml`) only for a problem id it hasn't handled that has lasted
its settle time since the later of its first sighting and the last wake (macOS's
`kern.waketime` or, after a restart, `kern.boottime`, or the kind node's Ready transition). One run at a time, the oldest
problem first; a problem that resolves is forgotten, so if it comes back it is new. An alert
that Alertmanager starts inhibiting leaves the list too (from servicemonitor 0.20.2 on), so the check takes it as resolved.
The settle time is 15 minutes, or an alert's own `settle` (minutes) in
`scripts/oncall/allowlist.yaml`: 5 for `ArgoCDSyncFailed`, which clears about 15 minutes
after one failed sync and so could clear before a 15-minute settle (PT-243). CronJob problems
wait 120 minutes (PT-264): `CronJobRunMissed`'s `settle`, and servicemonitor's own CronJob
problems in the script. A run missed while the laptop slept clears only at the CronJob's next
run, an hour or two after the wake: on 2026-12-13 a 15-minute settle filed four tickets for
one sleep. Since PT-266 (the alert) and PT-267 (servicemonitor's late CronJobs) a sleep
holds them back for 2h15m (below), so the settle is a second guard. An app's own CronJob alerts aren't in the allowlist: their `for:`,
in the app's repo, is their wait.
servicemonitor unreachable is a problem (`servicemonitor-unreachable`), and so is its 503
when a source didn't answer (`servicemonitor-degraded`); while it can't be read, the problems
it last listed stand, so its restart doesn't make them new. PT-14's watcher state
(`~/.local/state/easypeasyops/watchdog.json`) is read too, once it exists: its `alarm`
is `alerting-not-alive`, a `checked` older than 5 minutes is `watchdog-receiver-stopped`,
and an unreadable file is `watchdog-unreadable`. No kind node:
the check skips. Claude follows PT-228's `scripts/oncall/allowlist.yaml`; whether a run
may fix alone, and with which tools, is PT-229's (Brakes, below). A run that may not only
diagnoses, read only, and files or comments on one PT ticket.

Everything is in `~/.local/state/easypeasyops-oncall/`:

| File | What |
| --- | --- |
| `check.log` | One line per check: the problem count, the last wake, what waits and until when, and a run started |
| `runs/<time>-<id>.json` | One Claude run's JSON result (`session_id`, `result`, `is_error`, cost) |
| `state.json` | Problems seen, when first, and which were handled; the agent PRs it held or checked and what each may write (`pr_writes`, PT-323), and the problems whose fix it reverted; the app issues it will close (`app_issues`, PT-231); when a fix's problem was last listed (`last_listed`) and the tickets of cleared fixes it will close (`to_close`, PT-252) |
| `paused` | While it exists, no run starts: the check logs `paused: would start for <id>`. It says when and why it was paused |

```sh
scripts/oncall-check.py install                       # (re)install; the first install leaves it paused
tail ~/.local/state/easypeasyops-oncall/check.log     # its last checks
ls -t ~/.local/state/easypeasyops-oncall/runs | head -1   # its last run
scripts/oncall-check.py --dry-run                     # what it would start now, without starting it or saving
scripts/oncall-check.py pause [why]                   # stop starting runs; checks go on
scripts/oncall-check.py unpause                       # let it start runs
launchctl bootout gui/$(id -u)/com.easypeasyops.oncall-check   # remove the job
```

Run `install` again after the checkout moves: the job names the script by its path. To
stop a run under way, `pkill -f "claude -p --agent platform-devops-engineer"` (a ticket
close, PT-252, is `claude -p` without `--agent`, and ends within 5 minutes); the problem
stays handled, so it isn't retried until it resolves and comes back.
<!-- /PT-227 -->

<!-- PT-228: the allowlist -->
### What it may do alone (PT-228)

[`scripts/oncall/allowlist.yaml`](../scripts/oncall/allowlist.yaml) gives each alert in
this runbook's alert tables a class: `alone` (ship one of the alert's listed actions: a PR,
squash auto-merge, verify), `propose` (diagnose and ticket the fix, change nothing) or
`ignore` (a known laptop-wake effect). An alert not in the file is `propose`, and so is an
`alone` one whose `alone_if` label doesn't match: Argo CD's are alone on an app's staging
only, and nothing alone reaches prod (the front door's shared Gateway is `propose`). No action it
lists may change an `apps/*/envs/prod.yaml`, here or in an app's repo; a canary promote
or abort, a hand-run command, a breaking change for apps and a tag are never alone. The
file's top says its schema.
The check enforces the class (PT-323), not the agent: it reads the problem's alert, its
`class` and its `alone_if` against the alert's `labels` in `/api/problems`, and gives a run
the alone tools only for an `alone` alert that matches. Whatever it can't decide (an alert
not in the file, a problem that isn't an alert, no labels) only tickets.

**To change a class**: a PR that edits the alert's `class` (and `actions`, for `alone`)
and its one-line `reason`. One that makes an alert `alone` or widens an action's `writes`
waits for Emrah's read, auto-merge off: it widens what lands on the cluster with no one
watching. **A new alert row in a table above** needs its entry in
the same PR: `tests/test_oncall_allowlist.py` fails while the tables and the file
disagree, and while any action could change a `prod.yaml`.
<!-- /PT-228 -->

<!-- PT-230 -->
### Its record (PT-230)

Each run leaves three things:

- **A PT ticket per problem**: a Bug labelled `incident` (a drill's: `drill`, PT-384, The
  drill below) and `oncall-agent`, in the active
  sprint, titled `<name> in <namespace>: ...` (an Argo CD alert: in its Application; with
  neither, no ` in ...`), with what `/api/problems` said, the read-only evidence, the
  allowlist's class, the PR link and, with no PR, the likely cause (a PR's result is the
check's, after the merge). The same alert
  firing again while that ticket is open gets a comment on it, not a new one.
  The run moves the ticket it files to In Progress, and never closes it: its PR merges
  after the run ends. The check closes it (PT-252): when the brakes below confirm the fix
  cleared the problem (`#<n> cleared` in `check.log`), it comments the evidence on the
  ticket named in the PR's title (`oncall: PT-<n>: ...`) and moves it to Done, through a
  short `claude -p` run with only the Jira comment and transition tools (the Atlassian
  connector the runs use; no token of its own). It tries once: a failure logs
  `PT-<n> left open, closing it failed (...)`, and the ticket is Emrah's to close. A ticket
  with no fix (`propose`), or whose fix was reverted, stays In Progress for Emrah.
  `project = PT AND labels = incident AND labels = oncall-agent` lists the real
  failures, and the few drill tickets the check can't tell apart until someone relabels them;
  `labels = drill` in place of `labels = incident` lists the drills'.
- **A Slack post** in `#platform-alerts`, made by the check after the run: the ticket and
  PR links, the problem's name, namespace (an Argo CD alert's: its Application, PT-244) and
  class, nothing the run wrote in prose.
  `SLACK=0 scripts/oncall-check.py install` turns it off (`install` again without it turns
  it back on); the run's ticket then says "Slack: skipped (SLACK=0)". A post that fails is
  in `check.log`, and the run still finishes.
- **Its PRs** have branches starting `oncall/` and titles starting `oncall: `, so
  servicemonitor's history can mark their deploys apart from a person's.
<!-- /PT-230 -->

<!-- PT-229 -->
### Brakes (PT-229)

**Pause:** `scripts/oncall-check.py pause [why]` stops it starting runs; `unpause` lets the
next check start one. Paused, the check still records problems and still runs the brakes
below, so a failed fix is reverted even then.

The agent's PRs are those on an `oncall/` branch (PT-230); one that appears during a run is
that run's problem's (`pr_problems` in `state.json`). A run may fix alone
(the allowlist's actions; its tools are the `alone:` lines in `allowed-tools.txt`: revert a
merge in its own worktree and open one PR, no file edits) only when the allowlist is in
place, no agent PR is open, it opened fewer than **3 PRs in the last 24 hours**, GitHub can
be read, no fix for this problem was reverted, and the allowlist says `alone` for its alert
(PT-323, above). Otherwise the run only tickets, and
`check.log` says why (`ticket only: ...`).

An allowlist that doesn't parse (a bad edit, a half-written file) doesn't stop the check
(PT-333): its runs only ticket, as usual, `check.log` and the run's Slack post say
`The allowlist can't be read (<the parse error>)`, an open agent PR is held (and the check
pauses) as if it changed a `never` path, and alerts wait the default 15-minute settle.
Fix the file; the next check reads it again.

Every check, for the agent's PRs:

- **Open:** the check, not the agent, turns on squash auto-merge. It holds the PR instead
  (no auto-merge), pauses and posts to `#platform-alerts` when the PR changes a path on
  the allowlist's `never` lists (`apps/*/envs/prod.yaml`, the policies, the chart, the
  reusable workflows; the check reads them from the file, PT-285), is a second one open,
  is over the limit, or changes a path outside the `writes` of its problem's actions (kept
  per PR as `pr_writes` in `state.json` when the run ends; a PR no run opened has none, PT-323).
  A held PR has its auto-merge off (the check turns it off before it
  pauses, and tries again each check while that fails, PT-324), so it is Emrah's: merge it
  by hand or close it. Auto-merge turned on for a held PR is turned off again at the next
  check.
- **Merged 15 minutes ago, its problem still listed:** it opens GitHub's revert of that PR
  with squash auto-merge, pauses, and posts both links to `#platform-alerts`; it lands
  once `ci` is green. That problem is never fixed alone again (`reverted` in `state.json`).
  While servicemonitor can't be read it waits rather than revert on old data.
- **Merged 15 minutes ago, its problem gone:** `#<n> cleared` in `check.log`; the check
  closes the ticket in the PR's title (PT-252, Its record above).

The post goes as PT-230's does (`SLACK=0` skips it); without it the check still pauses,
and `check.log` says so. To start over
after a revert: read the post, fix or ticket the cause, then `unpause`.
<!-- /PT-229 -->

<!-- PT-232 -->
### The drill (PT-232)

`scripts/oncall-drill.py` breaks a staging on purpose, through a PR in the app's repo, and
goes red unless the agent responds. Its target is **oncall-drill**
([easypeasyops/oncall-drill](https://github.com/easypeasyops/oncall-drill)), a permanent
app kept for it: staging only (`http://staging.oncall-drill.localhost:8080`, alerts in
#oncall-drill-alerts-staging), never prod. Keep it; don't remove it like a throwaway app.
The GKE and EKS runs keep it off (`suspendedApps` in their profiles, logged as
`== oncall-drill-staging: off (suspended), not checked`): Argo CD deploys its staging from
its repo's `main`, so a cloud run that overlapped a drill deployed the fault and went red
(EKS run 49057741306, PT-241). The laptop and the nightly kind e2e still run it. The cloud
runs' canary drill (PT-304, The weekly GKE run) uses its v0.1.0 and v0.2.0 by digest, in
`oncall-drill-canary`, a namespace of the run's own: never its staging, never its `main`.

The first two faults are PLAT's "Break it on purpose" (`docs/tapes/break-it/`). The other
two (PT-248) deliver the same bad release through a merge to **this repo's `main`** (about an
hour each), so they skip while another PR to `main` has auto-merge on. The fifth, `slack` (PT-288), opens no PR
and leaves staging alone: it checks Alertmanager's failed sends (below), by hand on the laptop;
every cloud run drills the same refused sends (PT-340, The chaos drill).

| Fault | The PR | What fires |
| --- | --- | --- |
| `refused` | staging on the `linux/arm64` image inside the release it runs, not the release's digest | Kyverno refuses the Deployment: `ArgoCDSyncFailed` |
| `canary` | canary releases on (a PR, then the Rollout Healthy), then oncall-drill v0.2.0, whose `/` answers 500 without `GREETING` | the analysis aborts the Rollout, the Application is Degraded: `ArgoCDAppUnhealthy` |
| `platform` | canary releases on, as for `canary`; then v0.2.0 on a branch of oncall-drill's repo (`drill/pinned-<time>`, no PR), and a PR here that points `apps/oncall-drill/envs/staging.yaml`'s `values.revision` at it | `ArgoCDAppUnhealthy`, from a platform merge the agent may `revert-merge` alone |
| `decoy` | `platform`, and once the agent's revert PR is open, v0.2.0 on oncall-drill's `main` too, so the revert can't clear it | the same; the check must revert the agent's PR and pause (Brakes) |
| `slack` (PT-288) | no PR: it posts `OncallDrillSlackRefused` to Alertmanager, whose `drill-refused-slack` receiver (`deploy/kind/monitoring-values.yaml`) sends it with a token Slack refuses (`invalid_auth`; a fake value in git, never the real token), every minute until the stack's alert is in `/api/problems`, then resolves it. About 30 minutes; breaks: both alerts in #platform-alerts, maybe an agent ticket (below) | `AlertmanagerFailedToSendAlerts` (after about 7 minutes) and `AlertmanagerClusterFailedToSendAlerts` |

```sh
scripts/oncall-drill.py refused     # one drill by hand (about 45 minutes); or canary
scripts/oncall-drill.py platform    # merges to this repo's main (about an hour)
scripts/oncall-drill.py decoy       # as platform, then the check's own revert
scripts/oncall-drill.py slack       # by hand: refused Slack sends (about 30 minutes)
scripts/oncall-drill.py install     # the weekly job: Saturdays 10:00 or the next chance after, the next drill in turn
cat ~/.local/state/easypeasyops-oncall/drill-turn.json      # whose turn is next
tail ~/.local/state/easypeasyops-oncall/drill.log          # one line per drill: verdict and why
ls -t ~/.local/state/easypeasyops-oncall/drills | head -1  # the last drill's record
```

It **skips** (exit 0, no issue for the skip itself) when `drill.lock` exists in the state folder (another drill
or staged failure: a session staging one on oncall-drill leaves it too), an open PR in
oncall-drill changes its `staging.yaml` (or one here changes `apps/oncall-drill/envs/staging.yaml`), `/api/problems` isn't empty, or the node's memory is
at 78% or more; `platform` and `decoy` also when an open PR to this repo's `main` has
auto-merge on. Otherwise it holds `drill.lock` while it runs, and, for the faults with a PR, **always puts staging
back**: a PR that restores `staging.yaml` as it was, then Synced and Healthy.

**Which drill runs which week** (PT-295): the weekly job takes turns, an app drill, then
`platform`, then `decoy`, then an app drill again; the app drills alternate `canary` and
`refused`. `drill-turn.json` in the state folder records whose turn is next (`next`) and the
last app fault (`app`). Only a drill that ran, green or red, moves it on: a skipped attempt
leaves the same drill owed. To change the next one,
edit `next` (`app`, `platform` or `decoy`). `slack` isn't a turn: the cloud runs drill it
every Monday (PT-340).

**A Saturday the laptop was off** (PT-385): the drill runs at the next chance instead, once.
launchd makes up a calendar run missed in sleep but not one missed while the Mac was shut down
(seen 2026-12-19 and 2026-12-26: no drill, and nothing said so), so the job also starts every
30 minutes and returns at once unless the latest Saturday 10:00 has no drill yet
(`drill-turn.json`'s `drilled` is the Saturday the last drill ran for). What is owed is one
drill, however many Saturdays passed, and the next Saturday 10:00 owes the next one, even the
day after a late one.

- **Not straight after a start:** nothing runs until 30 minutes after the later of the Mac's
  wake or boot and the kind node's Ready, and nothing while the cluster can't be reached. These
  waits write nothing to `drill.log`; `drill-turn.json`'s `why` holds the last one.
- **A skipped attempt** (the guards above), or one that couldn't read them, is tried again
  3 hours later, so a guard that holds all week leaves at most 8 `skipped` lines a day in
  `drill.log`. A dead drill's failed put-back (below) is tried again as often, and each try
  comments on the issue: staging is still broken until one works.
- **A week with no drill**, for whatever reason (the laptop off all week, the cluster down, a
  guard that held, such as a PR to `main` stuck with auto-merge on): the first start after
  the next Saturday 10:00 opens or comments on the drill's issue (below), once, before it
  tries that week's drill. The comment names the latest missed Saturday, the Saturday the
  last drill ran for, and the last reason. The next drill that runs green closes the issue.
- **After a change to the job** (`StartInterval` came with PT-385), run
  `scripts/oncall-drill.py install` again from the main checkout: the plist names the script's
  path. With a Saturday owed, the first start, 30 minutes after the install, runs a real
  drill. Until it is installed again the old job's one start a week still obeys the waits
  above, so a Saturday start straight after a wake does nothing that week.

**Its ticket is labelled `drill`, not `incident`** (PT-384), which keeps
rehearsals out of the incident list. The check decides when it starts a run, never the agent,
and the run searches for an open ticket by the same label, so a real failure isn't added to a
drill's ticket:

| Drill | What it breaks | The ticket's label |
| --- | --- | --- |
| `refused`, `canary`, `platform`, `decoy` | `oncall-drill-staging`, the namespace and the Argo CD Application | `drill` for a problem there while `drill.lock` names that fault and its process is still `oncall-drill.py` |
| `slack` | nothing of its own: `AlertmanagerFailedToSendAlerts` in `monitoring`, the same as for a real failed send | `incident` |

Anything else is `incident`: a problem elsewhere during a drill, a run started after the drill
ended, a lock left by hand, unreadable or from a dead drill. When one of those was the drill's
after all, change its label to `drill` when you close it.

**A dead drill** (PT-321): a drill killed outright (SIGKILL, the laptop shut down or asleep
through it) never reaches its put-back. It leaves staging broken (its fault merged, Degraded
or a failed sync), `drill.lock` on disk, and for `platform`/`decoy` this repo's
`staging.yaml` on a `drill/pinned-*` branch (seen 2026-12-16, PT-320: about 40 hours). The
lock is JSON that records the pid, the fault, the stamp and the original `staging.yaml`
(and this repo's, for `platform`/`decoy`), so the **next drill puts it back**: a lock whose
pid isn't running gets the same put-back PRs from the recorded originals, a `dead-drill`
line in `drill.log` (*put back after a dead drill (pid N ...)*), the lock removed, then the
drill's own checks. A failed put-back, or an open PR still changing oncall-drill's staging,
goes red: the issue below, and the lock stays, so the next drill tries again. A lock from
before PT-321 (one line, `pid N, <fault> drill (PT-232), since ...`) recorded nothing: with
its pid dead it is only removed and logged, so check staging by hand. A decoy's pause and
`reverted` entry aren't put back (below). A hand lock (any other text) still skips until you
remove it; removing a drill's own lock by hand means you put staging back yourself.

**Green:** the check's run for one of the drill's problems (new after the fault merged: an
Argo CD alert, which `/api/problems` shows with no namespace, or one in `oncall-drill-staging`) answered with a ticket within 15 minutes of
the settle time; a run that opened a PR also saw it merge and the problem clear, not
reverted. Today a fault in an app's repo gets a ticket and no PR: the agent's
`rollback-staging` has no tools yet (Brakes, above), so it proposes it; an app cause also
gets an issue in oncall-drill's repo (PT-231, below). For `platform` a ticket alone is red
(*no PR for a platform merge*): green is the agent's `oncall/` revert PR merged and the
problem cleared. Its put-back restores this repo's `staging.yaml` too, when the agent's
revert didn't, and deletes the drill branch. For `decoy`, green is the check reverting the
agent's PR and pausing; afterwards the drill unpauses the agent and drops its problem from
`state.json`'s `reverted`, which would otherwise keep the agent from fixing that problem
alone again. Each `platform` or `decoy` drill is one of the agent's 3 PRs a day (Brakes).

**`slack`** checks the path a broken token takes to the on-call check (PT-258), not the
agent: green is `AlertmanagerFailedToSendAlerts` in `/api/problems` within 30 minutes of the
first refused send, then gone within 30 minutes of the last (the rule's rate window is 15
minutes); `drills/<time>-slack.json` keeps both `/api/problems` answers (`shown`,
`cleared`). The real token and staging are untouched. What it breaks: #platform-alerts gets
both failed-send alerts and their resolved messages, a real failed send during it looks the
same, and if the check's settle time ends first the agent proposes a ticket for it: close
that ticket as the drill's, its label changed to `drill`. By hand, never from the weekly job;
the cloud runs check the same refused sends on their own clusters every Monday (PT-340, The
chaos drill).

**Red** opens, or comments on, the platform issue "On-call drill is red" (`scripts/run-issue.sh`);
a green drill closes it. The issue and `drill.log` say why. To read one:

- *no Argo CD or oncall-drill-staging problem 30 minutes after the merge*: the fault didn't
  fire. `kubectl -n argocd get application oncall-drill-staging`; for `refused`, the
  sync's `operationState.message` should say `denied`.
- *no ticket from the agent by ...*: the check didn't start a run, or the run filed none. The
  issue quotes the check's last `check.log` line: `paused: would start for ...` is a paused
  agent; `waits for the run before it`, another problem first. A run that did start is in
  `runs/`: its `result` says what it did.
- *its PR didn't clear it: reverted*: the agent's fix was wrong; Brakes paused it.
- *the decoy didn't hold* (`decoy`): the agent's revert cleared the problem, so v0.2.0 on
  oncall-drill's `main` didn't land first or didn't break staging. drill.log has the
  decoy's merge time; compare it with the agent's PR's merge.
- *the drill itself failed* or *PUT BACK FAILED*: the drill's own PR or wait broke. Check
  oncall-drill's open PRs and `staging.yaml` on main, and put it back by hand with a PR if
  needed, then remove `drill.lock` if it is left. After a `platform` drill also check this
  repo's open `drill/platform-*` PRs, `apps/oncall-drill/envs/staging.yaml` on main
  (`revision: main`), and oncall-drill's `drill/pinned-*` branches (delete them once
  staging is Synced and Healthy). After a `decoy`, also the check's revert PR here,
  oncall-drill's `drill/decoy-*` PR (v0.2.0 on its `main`), `STATE/paused`
  (`scripts/oncall-check.py unpause` once staging is back) and the drill's problem in
  `state.json`'s `reverted`. The drill drops it itself only when it gets that far.
<!-- /PT-232 -->

<!-- PT-231 -->
### An app's problem (PT-231)

The run decides "platform or app" from the problem's namespace and its diagnosis. The
check names the app's repo in the run's brief when the namespace is an app's
(`<app>-<env>`, from `apps/<app>/envs/<env>.yaml`'s `values.repoURL`), or, for an Argo CD
alert, which has no namespace, when the problem's `application` (the alert's Argo CD
Application, from servicemonitor 0.16.0 on) is, and that repo is in
the easypeasyops org and isn't this one; only then does the run get the `app:` rules in
`allowed-tools.txt`, for that repo alone: `gh issue list`, `view`, `create`, `comment` and
`reopen`, and `gh pr list` and `view` to read its recent changes (PT-242). No PR of its own,
no file change, no `gh api` there; `rollback-staging` stays proposed. An app run also gets
`editJiraIssue`, to link its app issue in its ticket's description. Every run, app or not,
reads the platform repo's history with `git log` and `git show`.
A PreToolUse hook the check adds to the run (`--settings`,
`scripts/oncall/gh-issue-guard.py`) closes what a prefix rule can't: any Bash command
running `gh issue` or `gh pr` is refused unless it starts `gh issue` or `gh pr list`/`view`,
names `--repo`/`-R` exactly once,
names the repo the check set for this run (`ONCALL_APP_REPO`, from the env file, never the
model's text), and chains nothing (`;`, `&&`, `|`, redirects, a newline, `$(`, backticks,
and no `$` or `{` outside quotes: bash's `$'...'` and brace expansion could hide a flag). It
reads a backslash as bash does, escaping the next character, so `"x\\"; rm y` can't hide the
`;`, and refuses a backslash before a newline (PT-322). A
URL or `owner/repo#n` selector (it picks its own repo) and a `repo:`/`org:`/`user:` search
qualifier on a list are refused too.
A run with no app repo gets no `gh issue` or `gh pr` read at all; the one other `gh pr` it
lets through is the alone revert's `gh pr create` to this repo (`ONCALL_PLATFORM_REPO`, which
the check sets from `platform.yaml`; the permission rules decide whether the run has it). The same hook allows a `curl` only as
`curl -s <url>`, one plain command: the read rules match a prefix, so a flag after the URL
(`-o <file>`, `-X`, `-d`) would otherwise pass them. Likewise `git log` and `git show` only
as one plain command without `--output` (or an abbreviation of it), which writes a file.

- **A cause in the app's repo** (its release, code or config): the PT ticket as above, and
  one issue in the app's repo titled `<name> in <namespace>: ...` (an Argo CD alert: in its
  Application; with neither, no ` in ...`), with the alert, since when, the evidence and
  the change the app needs. The same alert again comments on the open issue, or reopens
  one closed in the last 7 days. The PT ticket links it, and so does the Slack post.
- **A cause on the platform** (a refused pod, the chart, a platform merge, the cluster) or a
  namespace that is no app's: PT only.

The check keeps the issue the run names (`app_issues` in `state.json`, only an issue in the
problem's app's repo) and closes it, with a comment, at the first check after the problem
left `/api/problems`, paused or not. While servicemonitor can't be read it waits.
<!-- /PT-231 -->

## Staging's deploy status

CI can't reach the cluster, so the cluster tells GitHub how staging went (PT-189, PT-353;
`deploy/platform/staging-status/`). Every 5 minutes the CronJob `monitoring/staging-status`
reads the Argo CD Applications (read only). For each `<app>-staging` that is Synced and
Healthy, it takes the service chart digest Argo CD synced and posts the commit status
`deploy/<app>-staging: success` on the platform commit that pinned that digest in
`apps/<app>/envs/staging.yaml`, unless the status is there already. It posts as the GitHub App
`stagingStatus` in `platform.yaml` names (PT-290; DESIGN, Who posts staging's status), with an
hour's token External Secrets makes from the App's key, never as a person's `gh` login. A pin
that never got Synced and Healthy gets no status. It needs no Mac; on the laptop it runs only
while the laptop is awake, as the cluster does.

```bash
kubectl -n monitoring logs -l app.kubernetes.io/name=staging-status   # what it posted, or why not
gh api repos/easypeasyops/platform/commits/<sha>/statuses --jq '.[] | .context + " " + .state'
```

It is on where `components.stagingStatus` is: `cluster.sh up` turns it on where the store has
the App's key. On a Mac, `up` copies the key from Keychain into a store that has none, so a
rebuilt cluster posts again with no step by hand (PT-402). Where neither has it (Linux, a
cloud), prod chart pins wait, and `up` prints a line that starts `staging status poster: off`,
before its closing reports. Load the key, then run `scripts/cluster.sh up` to turn the poster on:

```bash
scripts/load-staging-status-key.sh keychain <file.pem>   # Mac: GitHub's file into Keychain; `up` copies it
scripts/load-staging-status-key.sh               # from Keychain into the store now; prints no value
scripts/load-staging-status-key.sh <file.pem>    # without Keychain (Linux): GitHub's file
```

The last two write kind's store, the namespace `secret-store`. On GKE or EKS the store is the
cloud's secret manager: the key goes there, as `staging-status` with the key `private-key`.

Before that, check in GitHub that the App can do no more than post: its settings, Permissions,
Repository: Commit statuses `Read and write`, Metadata `Read-only`, all else `No access`; and
Install App, the org's installation: Only select repositories, this one alone.

The App's key (rotate it the same way, when it may have leaked):

1. The App's settings (github.com/organizations/easypeasyops/settings/apps/<slug>),
   Private keys, Generate a private key: a `.pem` downloads.
2. `scripts/load-staging-status-key.sh keychain ~/Downloads/<file>.pem`: it goes into
   Keychain as `easypeasyops-staging-status-key.0`, `.1`, ... through stdin only. Delete the
   `.pem`.
3. Run `scripts/load-staging-status-key.sh` and pull the new key out at once, or tokens fail
   for up to an hour:

   ```sh
   kubectl -n monitoring annotate externalsecret staging-status-key force-sync=$(date +%s) --overwrite
   kubectl -n monitoring annotate externalsecret staging-status-token force-sync=$(date +%s) --overwrite
   kubectl -n monitoring get externalsecret staging-status-key staging-status-token   # both Ready
   ```

4. Check the next run's log has no `refused the token` or `not posted`.
5. Back in Private keys, delete the old key. Lost with the laptop: delete it there first.

When a run's log says:

- **`refused the token (401)`:** the token expired while the laptop slept; External Secrets
  makes a new one within 10 minutes. If it stays:
  `kubectl -n monitoring get externalsecret staging-status-key staging-status-token`.
- **`no answer from GitHub`, run after run:** GitHub's API may answer from a new address.
  Compare `gh api meta --jq '.api[]'` with `githubCidrs` in the chart's `values.yaml`.
- **`not posted: HTTP Error 403`:** the App lost a permission or its installation.

**A Mac that ran the launchd job** that posted this until PT-353: its script is gone, so
stop the job and remove what it left. The key in Keychain stays: the loader
reads it.

```bash
launchctl bootout gui/$(id -u)/com.easypeasyops.staging-status
rm ~/Library/LaunchAgents/com.easypeasyops.staging-status.plist
rm -r ~/.local/state/easypeasyops-staging    # its log and posted.json
```

A status the check doesn't count: `gh api repos/easypeasyops/platform/commits/<sha>/statuses
--jq '.[] | .context + " " + .creator.login + " " + .state'` shows who posted it; only the
App's `<slug>[bot]` counts.

## Service chart changes

A PR that changes `charts/service/templates/`, `values.yaml` or `values.schema.json` is red on
CI's `chart changelog` job (`scripts/check-chart-changelog.py`, PT-310) until
`charts/service/CHANGELOG.md` gains a line under `## Unreleased` (or the next version's
heading, one main doesn't have yet). That line is what an app reads before moving its pin, so
it says what renders differently and whether an app must react (a major). A release's
version PR renames `## Unreleased` to the version's `## <v>` heading, so no line is left
without a version.

With nothing to tell apps (a comment, a template change that renders the same): put a line
`CHANGELOG: none` in the PR description, or add the `changelog-none` label, then rerun the
job; it reads both live. A change only to `charts/service/tests/` or `Chart.yaml` isn't
checked.

## Prod chart pins

A PR that moves `apps/<app>/envs/prod.yaml` to a service chart digest is refused by the
`apps` job (`scripts/check-prod-follows-staging.py`) unless staging has had that digest on
`main` (PT-175) and `<app>-staging` ran it Synced and Healthy: the commit status
`deploy/<app>-staging: success` on a commit that pinned it in `staging.yaml`, posted by the
status job's identity (PT-189, PT-290; Staging's deploy status above). A status anyone else
posted with that context doesn't count. A digest prod itself ran before needs no status, so a
rollback is never held up. `/platform-chart-pin` waits for the status before it opens prod's PR.

A digest prod was rolled back from is retired (PT-314): the rollback PR that moves prod's
chart off it also adds it to `apps/<app>/retired-digests.yaml` (`retired:`, one digest a
line, a comment with the version and the PR), and `/platform-rollback` does so. A later prod
pin to it is refused while the list names it, whatever its history. Re-pinning it means it
was fixed: remove it from the list in that same PR, the owner's call. Rolling back to an
older digest that isn't listed stays unblocked, with no status needed.

When the status is missing:

- **Staging isn't Synced and Healthy on it:** that is the finding. Fix staging first
  (`scripts/app-status.sh <app>-staging`); prod waits.
- **Staging is Healthy but nothing posted:** the poster is off or can't post.
  `kubectl -n monitoring get cronjob staging-status` finds none where the store never got the
  App's key (`cluster.sh up` said so); its log says why a run didn't post (Staging's deploy status, above). Then rerun
  the PR's `apps` job.
- **A Renovate prod PR, opened as soon as staging's pin merged:** red by design until
  staging is Healthy and the poster posts (up to 5 minutes, while the laptop is awake). Rerun
  its `apps` job once the status shows.

## Bills of materials

Each app release carries a bill of materials: BuildKit's SPDX 2.3 document, one per
platform (a single-platform image has just the one, unkeyed), attached to the image in the registry by the app's release workflow (`sbom: true`
in links' `release.yml`). `scripts/sbom-diff.py` compares two releases' documents and writes
Markdown for a PR comment listing what changed (PT-261): packages added, removed and
major-bumped, and a count of the other version changes. It reads `linux/arm64` (the laptop's
kind node) unless given `--platform`. A package is its purl without version or qualifiers (`pypi/protobuf`,
`deb/debian/login`). A major bump is the version's first number changing, after any epoch.
A name listed more than once (pip in the base image and the venv) shows all its versions.
The list itself fails nothing (the checks below can). Read it for a package nobody
expected (a new transitive dependency) and for a major bump the release notes don't mention. A
date-versioned package (`tzdata 2025b`, `ca-certificates 20250419`) is a major bump on
every update: expected. Lockfile changes in this repo's own PRs are
`scripts/dependency-diff.py`'s (PT-211).

By hand, for any two releases of an image:

```sh
for d in <old digest> <new digest>; do
  docker buildx imagetools inspect "ghcr.io/easypeasyops/<repo>/<app>@$d" \
    --format '{{ json .SBOM }}' >"${d#sha256:}.json"
done
scripts/sbom-diff.py <old>.json <new>.json --old-digest <old digest> --new-digest <new digest>
```

`imagetools inspect` only reads the registry: it starts no container.

**Checks** (PT-307): given Trivy's scan of the new document and `scripts/sbom-policy.yaml`
as JSON, the script also checks the packages the release adds or changes (removed and
unchanged ones never count). A finding is a critical CVE with a fix available, or a licence
outside the policy's `licences.allowed`. Licences are checked on the app's own dependencies
(pypi, npm, cargo, ...): an OS package (deb, apk, rpm) declares every licence in its
copyright file, so there the base image is the choice, and a generic one (the interpreter)
none; a package declaring `NOASSERTION` or `NONE` isn't checked. By hand, after the loop above:

```sh
jq '.SPDX // .["linux/arm64"].SPDX' <new>.json >new.spdx.json
trivy sbom --format json --scanners vuln --severity CRITICAL --ignore-unfixed \
  --distro debian/<version> new.spdx.json >vulns.json  # the distro= in the deb purls
yq -o=json scripts/sbom-policy.yaml >policy.json
scripts/sbom-diff.py <old>.json <new>.json --old-digest <old digest> --new-digest <new digest> \
  --vulns vulns.json --policy policy.json
```

`--distro` matters: BuildKit's document names no operating system, and without it Trivy
scans only the language packages. Trivy refuses a document with two kinds of OS package
("multiple types of OS packages", aipostit's vendored almalinux rpm): the script's
`trivy_input()` leaves the stray ones out and gives the distro, as the workflow uses it. **An exception** is an entry under `exceptions` in
`scripts/sbom-policy.yaml`: `package` as the finding names it (`pypi/pyyaml`), either `cve`
(its id) or `licence` (the expression as the finding shows it), and a `reason`. It drops
that one finding only; remove it once the package moves on. A licence the platform accepts
everywhere goes in `licences.allowed` instead.

**The PR comment** comes from `reusable-sbom-diff.yml`, on a PR that changes an env file's
`image.digest`: one comment, replaced on each push (a push that no longer moves a digest
says so). It runs the checks above on each moved release (Trivy v0.70.0, as the release
scan) and lists the findings in the comment. Its `fail-on` input says what they do:
`findings`, the default, fails the job after the comment is posted; `nothing` shows each as
a warning and fails nothing. A bill of materials it can't read or scan is a finding
too: with `findings`, rerun the job, or fix the release (built without `sbom: true`). Only
a moved digest is checked: an env file's first release (no digest before) isn't.
Here, servicemonitor's deploy PRs call it (`sbom-diff.yml`). An app calls it from its own
CI on PRs to its env files (`fail-on: nothing` under `with:` makes it a report only):

```yaml
  sbom-diff:
    if: github.event_name == 'pull_request'
    uses: easypeasyops/platform/.github/workflows/reusable-sbom-diff.yml@<platform.lock's SHA>
    permissions: { contents: read, pull-requests: write }
    with:
      files: |
        apps/<app>/deploy/envs/staging.yaml
        apps/<app>/deploy/envs/prod.yaml
```

"Could not read or scan the bills of materials" in the comment: the release has none (built
without `sbom: true`), the registry refused the read, or Trivy failed (its database
download, say); the run's log has the error. A red job with a finding: upgrade the package
in the app and release again, or add an exception (above) in a platform PR, then move the
app's lock to it.

## An app repo's dependency PRs merge themselves

`reusable-dependency-auto-merge.yml` turns on auto-merge for an app repo's low-risk Dependabot
PRs; DESIGN (Reusable workflows) says which those are. To turn it on in a repo:

1. The repo requires the `ci` check on `main` and allows auto-merge. Without a required
   check, GitHub merges at once, before CI has run.
2. Each entry in `.github/dependabot.yaml` gets `cooldown: { default-days: 7 }`, and its groups
   keep dev, patch and minor updates apart: a PR waits if any update in it does.
3. A job in `ci.yml`, beside the others and not in `ci`'s `needs`:

   ```yaml
     dependency-auto-merge:
       if: github.event_name == 'pull_request' && github.event.pull_request.user.login == 'dependabot[bot]'
       uses: easypeasyops/platform/.github/workflows/reusable-dependency-auto-merge.yml@<platform.lock's SHA> # platform.lock
       permissions: { contents: write, pull-requests: write }
   ```

Its comment on the PR gives the reasons when one waits: read them, then merge it by hand or
close it. A new push from Dependabot turns auto-merge off until it is checked again, one you
turned on yourself included. To stop it all, remove the job.

## CI on main

Every push to main runs `ci.yml` to the end: each push run has its own concurrency group
and is never cancelled; only a PR's newer push cancels its older run (PT-339).

- **A failure reaches you** as the issue "CI is red on main" (the `report` job,
  `scripts/run-issue.sh`): a red push run opens it, or comments on it while it's open, with
  the run's first red step. The next green push run closes it. A cancelled run reports
  nothing. `gh issue list --search "CI is red on main in:title"`.
- Push runs can finish out of order: a newer commit's green run can close the issue before
  an older commit's red run opens it again. Read the commit the issue's last entry names.

### Changed tests run many times

A PR that adds or changes a test file runs it many times before it merges (`ci.yml`'s
`stress-tests` job, `scripts/stress-tests.py`, PT-378), so a test that depends on timing goes
red there and not on main. Each file gets 60 runs, four at once per CPU so that tests wait for
it as on a busy runner. No run starts that is expected to end after 180 seconds, going by the
file's slowest run so far. A test that fails 1 time in 20 gets past 60 runs about 1 time in
20. The files are shared out over up to six runners; a PR that changes no test file skips the
job.

- **Red:** the log's last lines name each failing test and how often it failed
  (`tests/test_x.py::test_y: 3 of 60`); one failing run's output is above them. A failure in
  every run is a broken test, and `tests` is red too. In some runs, the test depends on
  timing: wait for the condition it needs, not for a fixed time, and don't let two processes
  share a half-written file (#1063, #1064 and #1144 are examples). Don't rerun the job until
  it is green: the test would fail on main.
- **A warning "time for 12 of 60 runs"**: the file is slow, or the PR changes more than six
  test files and some share a runner, so the job proves less about it. It doesn't fail the
  job.
- **Not run:** `integration` tests, servicemonitor's `test_layout.py` (it needs a browser), and
  tests that a PR breaks by changing only a script or `conftest.py`.
- **Not on the laptop:** it loads every CPU. There, run the one test file as usual.

## A platform PR's app e2e

`ci.yml`'s `app-e2e` runs app-template's python-template in staging through
`reusable-kind-e2e.yml`, on the PR's head commit: the platform and `charts/service/` from
the PR, app-template at the commit `app-ref` pins, its values files from there
(`values-files`). It runs on a PR that touches what an app runs on (the paths in
`app-e2e-scope`), about 15 minutes; any other PR, and a push to main, skip it.

- **Run it by hand** on any branch: Actions, CI, "Run workflow" (or
  `gh workflow run ci.yml --ref <branch>`).
- **Red:** the job log says which step. "Platform through Argo CD" failing once is retried
  in its own step with a warning; both failing, or "Deploy and check" failing, is the PR:
  the last lines before `FAIL:` and the namespace's state printed after it say what.
- **Slow:** the end of "Platform through Argo CD" lists each platform Application's
  seconds from the root's creation to created, first synced and Healthy, with its wave and
  sync count, slowest first; the per-pod start-up report follows it (PT-169).
- **Alertmanager delivers the Watchdog** (PT-287), a step of its own after start-up, in
  the platform's kind e2e and in the cloud runs (`cloud-run.yml`): `watchdog_check` in
  `scripts/lib/e2e-checks.sh` starts a webhook receiver in namespace `watchdog-probe` and an
  AlertmanagerConfig in `monitoring` that sends it `Watchdog` (first, with `continue`, so
  the platform's own routes still get it), then waits up to 5 minutes for one delivery.
  **Red:** no delivery; the step prints the Alertmanager resource's conditions and the logs
  of Alertmanager and the operator: a config the operator refused, Alertmanager not
  reloading, or Prometheus not reaching Alertmanager. It doesn't check the platform's own
  route tree; `tests/test_alerting.py` does, with amtool. Apps' e2e runs skip it.
- **Move app-template's pin** (`app-ref` in `ci.yml`) in a PR of its own, to a commit on
  app-template's main, never together with a platform change. The nightly below reads it
  from there.
- **dbcanary too** (`dbcanary-e2e`, PT-210): app-template has no database and no CronJob,
  so a PR that touches `charts/service/templates/database.yaml` or `cronjobs.yaml`,
  CloudNativePG's or the Barman Cloud plugin's chart pin or values, `tools/dbcanary/`,
  `apps/dbcanary/`, `scripts/kind-e2e.sh`, `scripts/lib/e2e-checks.sh` or `ci.yml` also runs
  dbcanary on a kind cluster of its own, with the bucket: this commit's chart with its
  values (`scripts/kind-e2e.sh dbcanary ops`), then its database Ready and its write
  CronJob, run once, succeeding. It runs beside `app-e2e`, so such a PR waits for the
  slower of the two; any other PR, and a push to main, skip it (`ci` counts that as
  passed).
- **The apps the PR touches** (`touched-apps-e2e`, PT-289): a PR that changes anything
  under `apps/<app>/` also runs that app's kind e2e, one matrix entry per app, each on a
  runner and kind cluster of its own, at most two at once (`max-parallel`), beside
  `app-e2e`. `scripts/app-e2e-apps.py` chooses the set from the changed paths (a manual
  run takes every app): the app's staging, else its one other environment, never prod; its
  code and values from its own repo at the env file's `values.revision` (this repo's PR
  commit for a tool whose values live here); the chart its env file pins, by digest; and
  the platform from the PR. It runs without the backup bucket, so `scripts/kind-e2e.sh`
  turns an app database's backups off (PT-299). It skips, saying why in the step's log:
  `dbcanary` (`dbcanary-e2e` runs it, with the bucket), and an app with no environment but
  prod (or one the PR removes). A PR that touches no app skips the job
  (`ci` counts that as passed). **Red:** as `app-e2e`; a red app whose repo's main changed,
  not the PR, is that repo's to fix.

## A platform PR's drills on kind

A cloud run takes main only, so a drill changed by a PR used to run for the first time after
the merge, on a paid cluster. `ci.yml`'s `drills-e2e` (PT-349, `drill-e2e.yml`) brings the
platform up on a kind cluster of its own at the PR's head commit and runs the drills the PR
changes, with the commands the cloud runs use (the priority drill is kind's alone). `scripts/changed-drills.sh` picks them from the
changed paths (the first two after the Watchdog step above, whose receiver they read); a PR
that changes none skips the job (`ci` counts that as passed), and a manual
CI run runs them all.

| Drill | On kind before the merge | When the PR changes |
|---|---|---|
| A real fault's alert, a refused Slack send (The chaos drill) | yes, both | `scripts/lib/alert-drill.sh`, `scripts/cloud-run.sh`, `scripts/cloud/kind.sh` |
| The canary drill | yes | `scripts/canary-drill.sh` |
| The sample limit drill (App scrape alerts) | yes | `scripts/sample-limit-drill.sh` |
| A new app's first deploy | yes, with `new-app.py --local` | `scripts/cloud-new-app.sh` |
| The priority drill (`scripts/priority-drill.sh`): prod takes staging's place on a full node | yes; no cloud runs it | the script, `deploy/platform/priority-classes/` |
| All of the above | yes | `scripts/lib/e2e-checks.sh`, `scripts/changed-drills.sh`, `drill-e2e.yml` |
| The restore drill | no: the nightly runs it on kind (below) | |
| The node drill (`scripts/node-drill.sh`) | no: only on a cloud | |
| The upgrade drill (`scripts/upgrade-drill.sh`) | no: only on a cloud | |

- **Why not the node drill:** it judges times (a database failover, at most 30 s
  unanswered). A two-node kind cluster would fit the runner's memory (the one node holds about
  5 of its 16 GB), but both nodes would share its 4 CPUs and one disk, so a drain that restarts
  half the platform would time the runner, not the platform. It also needs shortly's second pod
  and database instance and a second front door proxy, which only the cloud profiles set. A
  change to it still proves itself on the cloud run its merge starts.
- **Why not the upgrade drill:** it probes shortly through an upgrade from the last green
  cloud run's commit, so it needs the apps and that history.
- **Why the new app is `--local` here:** a PR has no ztest secrets (they are main's alone), so
  a cloud run's onboarding through GitHub and Slack (PT-341) first runs after the merge.
- **What kind can't show:** what is a cloud's own, such as its load balancer, its workload
  identity or a control plane that refuses calls while it resizes.
- **Red:** the failing step's `FAIL:` line, read as the cloud run's step of the same name (The
  weekly GKE run, Read a failure). A red drill doesn't stop the ones after it.

## The nightly app e2e

`nightly-app-e2e.yml` runs every app's kind e2e on main's head, one job per app and
environment, at 02:17 in Los Angeles (03:17 in summer: the cron is 10:17 UTC). It catches
what `app-e2e`'s path filter misses and drift that no PR makes (an upstream image tag, a
Helm repo, the runner image). It isn't part of the `ci` gate; a red job is a signal to look.
It starts 7 to 13 hours late, usually late morning in Los Angeles: GitHub delays (and
drops) scheduled runs in this repo at any hour, so a later cron wouldn't help (PT-96).

- **What it runs:** app-template's python-template in staging with `ci.yml`'s `app-e2e`
  inputs (its `app-ref`, values files and main's chart). The `matrix` job reads them;
  renaming `app-e2e` or its inputs breaks it, loudly. Then every app under `apps/` that
  `scripts/app-e2e-apps.py --all` lists, the entries a manual run of `touched-apps-e2e`
  takes (A platform PR's app e2e, above; PT-300): today deploybot (ops), oncall-drill
  (staging), servicemonitor (ops) and shortly (staging, its database's backups off:
  PT-299), each at its env file's pin and chart digest. At most
  two at once (`max-parallel`, as `touched-apps-e2e`). The apps the script skips are in
  the `matrix` job's log, one `skip <app>: <why>` line each, in the script's words: today
  only dbcanary (its line names ci.yml's `dbcanary-e2e`; at night the restore drill below
  runs it). An app added under `apps/`, or taken out of `SKIP`, joins the night by itself.
- **And a restore drill** (PT-170): the job `restore drill (dbcanary on kind)` brings up a
  kind cluster of its own with the backups on and Argo CD deploying dbcanary alone
  (`APPS=dbcanary scripts/cluster.sh up`). It waits for dbcanary's first base backup and WAL
  in SeaweedFS, then runs its restore drill once, as the GKE run does
  (`scripts/cloud-run.sh kind drill s3://cnpg-backups`). A failed drill makes the night red,
  with the drill's log and the backups' state. It runs beside the e2e, so the night takes as
  long as the slower of the two.
- **Then a rebuild drill** (PT-206), in the same job: `scripts/rebuild-drill.sh before`
  writes a marker row (`run-<run id>-<attempt>`) to dbcanary's database and waits until the
  bucket has the WAL that holds it; `scripts/cluster.sh down` and `up` rebuild the cluster;
  `scripts/rebuild-drill.sh after` reads the row back and checks what the laptop's down and
  up lost once (PT-186, PT-196, PT-204, PT-205). The runner has no Keychain, so
  `tests/fake-keychain/security` stands in for it from the first `up`. Green proves:
  - the database came back from the bucket, with its last archived rows, not new and empty;
  - it archives again: a fresh WAL segment reaches the bucket after `up`;
  - Grafana's and Argo CD's admin passwords, and an app's keys in the store (the first app
    in `deploy/secrets/app-stores.yaml`), are the ones Keychain kept.

  It adds about 8 minutes to the job (run 48897517588): about 16 minutes, as long as the
  apps' e2e, two rounds of about 8 (run 49714131004, PT-300). **Red:** the failing step and its `FAIL:`
  line say which. A red `down, then up` (and its retry): `up`'s `databases:` lines say
  what the restore did (The backup bucket, A rebuilt cluster's databases, below). A red
  `after` step: `no table rebuild_drill` or `row ... not there` means `up` started the
  database empty instead of from the bucket; `WAL ... not archived` that it came back but
  can't archive (its folder wasn't moved aside); a password or `secret-store/<app>` line
  that Keychain's copy didn't reach the new cluster. Each failure prints the Cluster's
  conditions and bootstrap, and the bucket's top folders.
- **And onboarding** (PT-209): the job `new app (new-app.py on kind)` runs
  `new-app.py create` and `staging` with `--local` for a throwaway app, `newapp-nightly`,
  from app-template's head: nothing on GitHub changes (no repo, push, tag or PR). It builds
  the app's image, loads a placeholder key into the app's store, and deploys it with
  `scripts/kind-e2e.sh` at the chart new-app pinned; red at `The new app deployed and
  answering` means a new app's first deploy would fail today (the template, new-app.py or
  the platform). To try an app-template branch before it merges:
  `gh workflow run nightly-app-e2e.yml -f template-ref=<branch>`.
- **A failure reaches you** as the issue "Nightly app e2e is red": a red scheduled night
  opens it, or comments on it while it's open, and the next green night closes it (the
  `report` job, PT-180). GitHub's email alone was easy to miss (PT-96): it goes, for a scheduled run, to
  the account that last changed the `cron:` line, for a manual run to whoever started it
  (manual runs open no issue).
- **Run it by hand:** `gh workflow run nightly-app-e2e.yml --ref <branch>` runs that
  branch's head.
- **Red:** the failing job's log, as for a PR's app e2e above: the app's pin or values
  against main's platform, main itself, or drift.

## Onboarding e2e

`onboarding-e2e.yml` onboards a throwaway app for real once a week (PT-291). The run is
Wednesdays at 07:29 in Los Angeles, 08:29 in summer (the cron is 15:29 UTC). Like the
nightly, it can start hours late. The nightly's onboarding uses `--local` and proves only
the local half. This run proves the GitHub and Slack half, without touching platform main or
the laptop cluster.

- **What it runs:** `new-app.py create` and `staging --no-merge` for `ztest-<yyyymmdd>-<run
  number>`, from app-template's python-template. That covers:
  - the repo, its settings and its `ci` ruleset;
  - the first release, and the digest PR in the app's repo;
  - the Slack channels #<app>-alerts-staging and -prod, with `slack.invite`'s people
    invited;
  - the platform PR that adds the app, its store and its routes.

  That PR doesn't auto-merge. The run waits for its `ci`, where `check-apps.py` renders the
  app from its new repo and verifies its image's attestation. Then it pulls the released
  image by digest and deploys it on the runner's own kind cluster with
  `scripts/kind-e2e.sh`, as the nightly's new-app job does. Red at `The new app deployed and
  answering` means a new app's first deploy would fail today.
- **It removes the app** in its last step, `Remove the app`, which runs whatever the
  outcome: `scripts/ztest-reap.py --app <app>`. That step closes the platform PR and deletes
  its branch, deletes the repo and archives both channels. A Slack bot can archive a channel
  but not delete it. Then it looks again and goes red if anything is left. The app's ghcr
  package stays: the token can't delete packages.
- **The GKE and EKS runs onboard one too** (PT-341), `ztest-<yyyymmdd>-<run id><attempt>`,
  and deploy it on their cluster (The weekly GKE run, below). Their job *Remove the ztest-
  app* (`scripts/ztest-reap.py --run <run id>`) removes it once the cluster is gone,
  whatever the outcome, cancelled too.
- **The reaper**, `ztest-reaper.yml`, runs after each onboarding run and every 6 hours. It
  removes every `ztest-` app with anything older than 3 hours (`scripts/ztest-reap.py
  --hours 3`). An onboarding run's job times out after 2.5 hours, and a cloud run with its
  teardown after 2 hours 50, so a live run is never touched. A reap that removed something is
  red: a run's teardown didn't happen. Look at that run's `Remove the app` step. To see what it would remove: `gh workflow run ztest-reaper.yml -f
  dry-run=true`.
- **Standing permission** (Emrah, 2026-12-15): this workflow and its reaper may create and
  delete `ztest-` repos in the org; so may the GKE and EKS runs, from the merge of PT-341's
  PR. That covers only the repos those workflows make, and the
  reaper deletes a `ztest-` repo only if it was made from app-template. It covers nothing
  done by hand: a session or agent still needs Emrah's go-ahead for each repo it creates or
  deletes. Never give a real repo or channel a `ztest-` name.
- **Dormant until turned on.** Both workflows are skipped until the repository variable
  `ZTEST_ONBOARDING` is `on`; without it a cloud run's new app is `new-app.py --local`. Their jobs run in the environment `ztest`. Its deployment
  branches are main only, so no branch or PR run can read its secret `ZTEST_GH_TOKEN`. That
  secret is a fine-grained PAT, or a token with the same rights, owned by the org. It needs
  All repositories with:
  - Administration: write (create and delete repos, rulesets);
  - Contents, Pull requests and Workflows: write (the push includes `.github/workflows`);
  - Actions and Metadata: read. (Fine-grained PATs have no Checks permission: the run reads
    its platform PR's `ci` with its own `github.token`.)

  The Slack bot's token is the existing repository secret `SLACK_BOT_TOKEN`. To turn it on:
  ```bash
  gh api -X PUT repos/<org>/platform/environments/ztest \
    --input - <<<'{"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}'
  gh api -X POST repos/<org>/platform/environments/ztest/deployment-branch-policies -f name=main -f type=branch
  gh secret set ZTEST_GH_TOKEN --env ztest -R <org>/platform   # pastes the token, not shown
  gh variable set ZTEST_ONBOARDING --body on -R <org>/platform
  gh workflow run onboarding-e2e.yml -R <org>/platform        # the first run, from main
  ```
- **A failure reaches you** as the issue "Onboarding e2e is red", or "ztest reaper is red"
  (`scripts/run-issue.sh`). The next green run closes it. Manual runs report too, except the
  reaper's dry runs.
- **Red at `new-app.py staging`, the digest PR not merged:** the run deletes the app's repo,
  so the step's own last lines are the only record. They give the PR's state, merge state
  and auto-merge, each of its CI runs, and the last 40 lines of each failed job in a failed
  run's log (PT-396; `ci`, the summary job, only when no other job is there). A failed run
  ends the wait at once; only a PR still pending waits the full 30 minutes.

## Adopter e2e

`adopter-e2e.yml` proves another org can adopt the platform (PT-297; PLAT, Adopt the
platform). Its job `adopt as a made-up org` runs `scripts/adopt-as.sh made-up-<run id>
acme-platform acmeplat`: the adopter's step 2 on the checkout (`platform.yaml`'s org, repo,
prefix and staging-status App, and the copies no file can read it for), then the adopter's
check, `test_platform_config.py` and `test_bootstrap_check.py`.

- **On every PR** that's all, in about a minute. It isn't part of `ci`, so a red one doesn't
  block the merge, but read it: `still names <org> after adopting as made-up-<run id>` with the
  file and line is a name an adopter would have to find by hand. Read it from
  `platform.yaml` (or the chart's `org`/`repoURL`). Only these may keep it: docs and
  `*.md`, tests and fixtures, `apps/`, `tools/servicemonitor/`, `tools/deploybot/`, `expiries.yaml`, the
  provenance canary and the label domain `<org>.github.io` (the script's comment says why).
- **Weekly** (Thursdays at 03:43 in Los Angeles, 04:43 in summer; the cron is 11:43 UTC) and
  by hand (`gh workflow run adopter-e2e.yml`), the platform then comes up on the runner's kind
  cluster with `scripts/cluster.sh up` (`ARGOCD_APPS=0`, `SLACK=0`), from the made-up repo.
  That repo isn't on GitHub: the runner serves the rewritten tree as one commit at
  `https://github.com/made-up-<run id>/acme-platform.git` (`scripts/git-https-server.py`), the
  cluster's CoreDNS answers `github.com` with the runner, and Argo CD takes that repository
  as insecure (a self-signed certificate). Charts come from OCI registries, so only git goes
  there; a URL still naming our repo gets a 404 and the start-up fails. No apps: a made-up
  org has no released chart or images. No Headlamp: its chart downloads from `github.com`,
  which here is the runner (PT-429).
- **Then the bootstrap drill** (`scripts/bootstrap-drill.sh`, PT-352): it merges to that repo's
  `main` a new bootstrap spec and fixed parameter, a spec the API server refuses, and
  `selfManaged` off and on, with no `cluster.sh up`. Each must land, or change nothing, with
  the root and its children Synced and Healthy. A `FAIL: <what>: not within 420s` prints every
  Application and the bootstrap's own conditions.
- **Red at the start-up:** the retry's `kubectl -n argocd get applications` and the step
  `The git server's log` show which Application failed and what it fetched. A
  `repository not found` for our repo is a URL that doesn't come from `repoURL`. An
  `Unknown` Application with `x509: certificate relies on legacy Common Name field` is a
  chart that downloads from `github.com`: turn its component off there, as Headlamp's.
- **A failure reaches you** as the issue "Adopter e2e is red" (scheduled runs only). The next
  green one closes it.

## Argo CD alerts

Tickets, never pages: a stuck Argo CD doesn't break what already runs, it stops new changes
from landing. They cover every app's Applications (`<app>-<env>`, label `name`) and the
platform's own. Rules: `deploy/argocd/platform/files/argocd-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `ArgoCDAppOutOfSync` | An Application has differed from git for 15 minutes (auto-sync normally takes about a minute) | `kubectl -n argocd get applications`; `kubectl -n argocd get application <name> -o jsonpath='{.status.conditions}'` |
| `ArgoCDAppUnhealthy` | Degraded, Missing or Unknown for 10 minutes (a canary between steps is Suspended or Progressing, never this) | `kubectl -n argocd get application <name> -o jsonpath='{range .status.resources[?(@.health.status!="Healthy")]}{.kind}/{.namespace}/{.name}: {.health.message}{"\n"}{end}'` |
| `ArgoCDSyncFailed` | A sync was refused in the last 15 minutes (admission policy, invalid manifest, failed hook), even if a retry worked | `kubectl -n argocd get application <name> -o jsonpath='{.status.operationState.message}'` |
| `ArgoCDDown` | No application controller scraped for 10 minutes: nothing syncs, nothing self-heals, and the three above are blind | `kubectl -n argocd get pods`; `kubectl -n argocd logs statefulset/argocd-application-controller --tail=50` |
| `ArgoCDCantReachGit` | The repo server's ls-remote or fetch has failed in every 10 minutes for an hour: GitHub (or an app's repo) unreachable, or its credentials refused. Argo CD can't compare, so every Application shows `Unknown` with a `ComparisonError` and `ArgoCDAppOutOfSync` fires first (after 15 minutes); this one names the cause. Nothing merged lands. The laptop offline for more than about 50 minutes raises it too; it clears within 10 minutes of being back online | `kubectl -n argocd logs deploy/argocd-repo-server --tail=50`; `kubectl -n argocd get application <name> -o jsonpath='{.status.conditions}'` |
| `ArgoCDRepoServerDown` | No repo server scraped for 10 minutes: nothing renders, so nothing merged lands, and `ArgoCDCantReachGit` is blind | `kubectl -n argocd get pods -l app.kubernetes.io/name=argocd-repo-server`; `kubectl -n argocd logs deploy/argocd-repo-server --tail=50` |
| `ArgoCDApplicationSetDown` | No ApplicationSet controller scraped for 10 minutes: a new app or environment in `apps/` gets no Application ("`<app>-<env>` missing" below) | `kubectl -n argocd get pods -l app.kubernetes.io/name=argocd-applicationset-controller`; `kubectl -n argocd get applicationset apps -o jsonpath='{.status.conditions}'` |

Then the tables below, and the app's own runbook for its Application.

### An Application that won't sync

```sh
kubectl -n argocd get applications
kubectl -n argocd get application <name> -o jsonpath='{.status.sync.revision}{.status.sync.revisions}{"\n"}{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}{.status.operationState.phase}: {.status.operationState.message}{"\n"}'
kubectl -n argocd get pods
kubectl -n argocd logs deploy/argocd-repo-server --tail=50
```

The first line is the synced revision: one commit for a platform Application
(`.revision`), three for an app's (`.revisions`: the service chart's digest, the app
repo's commit, this repo's commit, in its sources' order).

An app's Application (`<app>-<env>`):

| What you see | Cause | Fix |
| --- | --- | --- |
| Synced, but to an older revision | Not polled yet (every 60 s), or the repo server can't reach GitHub | Wait a minute; `kubectl -n argocd annotate application <name> argocd.argoproj.io/refresh=normal --overwrite` forces a check; then the repo server's logs |
| `ComparisonError` | The service chart doesn't render with the app's values (a typo, a bad value), or the env file here names a digest or a file that doesn't exist. On every Application at once (sync `Unknown`), with github.com in the message: the repo server can't reach git (`ArgoCDCantReachGit`) | The message names the template or the file; fix it in a PR. Nothing changed in the cluster. CI here (`apps` job) renders every env file, so the break is usually in the app's repo |
| `<app>-<env>` missing | The ApplicationSet isn't running (`ArgoCDApplicationSetDown`), or can't read `apps/` (`ArgoCDCantReachGit`) | `kubectl -n argocd get applicationset apps -o jsonpath='{.status.conditions}'` |
| Sync failed, a webhook denied the request | An admission policy refused a Pod | Admission policy refuses pods, below |
| Sync failed, `ClusterRole` or `ClusterRoleBinding` "is not permitted in project" | The app's values set `rbac.clusterRead` and its project doesn't allow it: nothing was applied, the app runs what it ran | The app turns the value off in its repo. Or, if it should have cluster-wide read access: a PR here adding it to `CLUSTER_READ_APPS` (`scripts/check-apps.py`) and both objects, by name, to `apps/<app>/project.yaml` (DESIGN, The service chart) |
| OutOfSync, auto-sync not running | Someone turned auto-sync off (break glass, below) and didn't turn it back on | After checking git says what should run: `kubectl -n argocd delete application <name>`; the ApplicationSet recreates it from git |
| OutOfSync on the HTTPRoute or the `<app>-stable`/`<app>-canary` Services only | The Application lost its `ignoreDifferences` for what Argo Rollouts owns (an edited Application) | The ApplicationSet restores it within seconds; if not, delete the Application to have it recreated |
| Synced, Progressing or Degraded | The app's own pods, a canary or a hook | The app's runbook |

A platform Application (`kubectl -n argocd get applications -l app.kubernetes.io/part-of=platform`):

| What you see | Cause | Fix |
| --- | --- | --- |
| `kyverno-policies` fails with a webhook error | Kyverno's admission webhook isn't serving yet | It retries for about 9 minutes; if it still fails, `kubectl -n kyverno get pods` |
| `monitoring` Degraded on an ExternalSecret | It can't read the store: the value isn't there yet (`cluster.sh create` writes `grafana-admin`; Slack's bot token comes from Keychain, copied by `cluster.sh up`, and `up` leaves Slack out, and fails, when there is none: Slack alerts), or the store isn't Ready (`secret-store`, below) | `kubectl -n monitoring get externalsecret -o wide`; `kubectl -n monitoring get externalsecret <name> -o jsonpath='{.status.conditions}'` |
| `barman-cloud` stays Progressing or Degraded | Its Certificates aren't issued: cert-manager isn't running, or its webhook refused the Issuer before it was serving (the sync retry catches up) | `kubectl -n cnpg-system get certificates,issuers`; `kubectl -n cert-manager logs deploy/cert-manager --tail=30` |
| An app's `<release>-db-backup` ExternalSecret isn't Ready | The `backup-bucket` store refuses it: the namespace lacks the app label its conditions select, or the store's reader can't get `seaweedfs-s3` | `kubectl get clustersecretstore backup-bucket -o jsonpath='{.status.conditions}'`; `kubectl -n <ns> describe externalsecret <release>-db-backup` |
| `monitoring` stays Progressing on `Certificate/kps-admission` | Its Certificate isn't issued: cert-manager isn't running, or its webhook refused the Issuer or Certificate before it was serving (the sync retry catches up). The operator (wave 1) waits for it | `kubectl -n monitoring get certificates,issuers`; `kubectl -n cert-manager logs deploy/cert-manager --tail=30` |
| `external-secrets` stays Progressing, its webhook pod in ContainerCreating | Its Secret `external-secrets-webhook` isn't issued: cert-manager isn't running, or its webhook refused the Issuer or Certificate before it was serving (the sync retry catches up) | `kubectl -n external-secrets get certificates,issuers`; `kubectl -n cert-manager logs deploy/cert-manager --tail=30` |
| `secret-store` stays Degraded | A ClusterSecretStore can't read its namespace: External Secrets isn't running, or its token request for the store's reader was refused | `kubectl get clustersecretstore`; `kubectl get clustersecretstore platform -o jsonpath='{.status.conditions}'`; `kubectl -n external-secrets logs deploy/external-secrets --tail=30` |
| `kyverno-policies` (wave 1) never appears | A wave-0 Application isn't Healthy, so the root waits | Fix that one first: `kubectl -n argocd get application platform -o jsonpath='{.status.operationState.message}'` |
| OutOfSync on a webhook's `caBundle` or an aggregated ClusterRole | A field another controller writes, missing from the child's `ignoreDifferences` | Add it in `deploy/argocd/platform/templates/applications.yaml` (a PR) |
| `ComparisonError` on a chart | The registry is unreachable, or a digest in `deploy/argocd/platform/values.yaml` doesn't exist | The repo server's logs; `uv run pytest -m integration tests/test_platform.py` checks every pin against its registry |

### Turn an app environment off and on

To stop an environment and keep it (PT-126), set `enabled: false` in
`apps/<app>/envs/<env>.yaml` and take its hostnames out of `apps/front-door-probes.yaml`, in
one PR (`check-apps.py` refuses either alone, and an env pinned below service chart 1.9.0).
The merge turns it off within a minute: nothing runs (its pods, workers, Redis and CronJobs
at rest, its database hibernated), and nothing alerts (no PrometheusRule, ScheduledBackup or
ExternalSecret). The namespace and its PVCs stay. Its Application shows Synced and Healthy,
or Suspended with a database. To turn it on, remove the line and put the probes back: it
comes back as it was, its Secret from the store again. Never delete the env file to stop an
environment: its Application goes and the app keeps running, orphaned.

### Break glass: turn auto-sync off

Only when the cluster must run something git doesn't say yet (git or GitHub unreachable
mid-incident). Argo CD reverts a hand edit within seconds, so turn auto-sync off first; say
so in the incident channel, and turn it back on, from git, as soon as you can.

```sh
kubectl -n argocd patch application <name> --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
```

- **An app's Application.** The ApplicationSet leaves the sync policy as you set it. To
  restore it, put what should run in git, then `kubectl -n argocd delete application <name>`:
  it has no finalizer, so the app keeps running, and the ApplicationSet recreates the
  Application from git within seconds.
- **A platform Application.** The root (`platform`) puts a child's spec back, and
  `platform-bootstrap` puts the root's, so patch from the top: `platform-bootstrap`, then
  `platform`, then the child. To restore them: `scripts/cluster.sh up`, which applies the
  bootstrap as git has it; the bootstrap then restores the root, and the root the child.

### Argo CD broke itself

Argo CD syncs its own install (the `argocd` Application: `charts.argocd` in
`deploy/argocd/platform/values.yaml`, values in `deploy/kind/argocd-values.yaml`). A bad
change there can stop it syncing anything, the fix included: the controller or repo server
crash-looping, `argocd-cm` refused, a version that won't start. Its CRDs are never pruned
(`Prune=false`), and an Application that would render nothing prunes nothing, so the
Applications and what they run stay; only syncing stops. Signs: `ArgoCDDown`,
`ArgoCDRepoServerDown`, or every Application stuck at the revision before the change.

1. Revert the change on `main` (a PR, as usual): the fix has to be in git first, or Argo CD
   breaks itself again as soon as it is back.
2. From a checkout of that `main`: `ARGOCD_HELM=1 scripts/cluster.sh install`. Helm
   installs this checkout's Argo CD over the broken one (taking its objects over), the
   Application then finds git and the cluster the same, and `install` hands the release back
   to it.
3. Check: `kubectl -n argocd get application argocd` Synced and Healthy;
   `kubectl -n argocd get secret -l owner=helm` empty.

If it still syncs but keeps putting a bad value back while the revert waits for review: break
glass on `platform`, then on `argocd` (above), and the same `ARGOCD_HELM=1` install.
`cluster.sh up` puts both back.

## Admission policy refuses pods

Kyverno checks every Pod in an app's namespaces (the ones labelled
`easypeasyops.github.io/app`) before it is created (`deploy/policies/`). Pods that are
already running are never touched, so a refusal blocks deploys and scale-ups, not traffic.
Find which case it is:

```sh
kubectl -n <ns> get events --sort-by=.lastTimestamp | grep -i -E 'denied|webhook' | tail
kubectl -n kyverno get pods
kubectl get imagevalidatingpolicy,validatingpolicy     # READY must be true
```

Events are gone from the API an hour after they last happened; they stay in the logs (Logs,
Kubernetes events): `involvedObject.namespace:=<ns> reason:=FailedCreate` there.

| Message | Cause | Fix |
| --- | --- | --- |
| `our images must be a release digest with provenance…` | An unreleased or unattested image: a CI build, a fork, or a per-platform child digest instead of the release's index digest | Deploy the digest from the GitHub Release notes. `scripts/verify-image.sh <ref>` tells you why it fails |
| `image ghcr.io/easypeasyops/…:… does not have a digest` | A tag was used | Use `@sha256:…`; tags are never verified |
| `provenance names a different repository than the image's` | The image was built and signed by another of our repos' release workflows (`ghcr.io/easypeasyops/<repo>/<app>` must come from `easypeasyops/<repo>`) | Treat as suspicious: an image pushed under another repo's name. Find who pushed it |
| `an app image must be ghcr.io/easypeasyops/<repo>/<app>, built from a <app>/vX.Y.Z tag` | An app image built from another app's tag, or a name without the app part | Treat as suspicious unless it's a mistyped name: one app's release published as another |
| `provenance is not from a GitHub Actions workflow build` | The attestation exists but describes a different build | Treat as suspicious: who produced this image? |
| `failed calling webhook "…kyverno…"` or `context deadline exceeded` | Kyverno is down or slow, or it can't reach `ghcr.io` / Sigstore (Rekor, TUF). The policy fails closed, so **every** new Pod in every app namespace, databases included, is refused | `kubectl -n kyverno logs deploy/kyverno-admission-controller --tail=50`; propose `kubectl -n kyverno rollout restart deploy/kyverno-admission-controller` |

**Break glass**, only when Kyverno can't be recovered and pods must start (for example a
node died and prod is below its minimum). It needs cluster-admin. Say so in the incident
channel first:

```sh
# 1. Stop Argo CD putting the policy back: auto-sync off from the top, since each one
#    restores the next: the bootstrap, the root, then the policies.
kubectl -n argocd patch application platform-bootstrap --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
kubectl -n argocd patch application platform --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
kubectl -n argocd patch application kyverno-policies --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
# 2. Remove the provenance policy (the webhook follows within seconds).
kubectl delete imagevalidatingpolicy require-release-provenance
# 3. If Kyverno itself is down, the webhook still fails closed: remove its configurations.
kubectl get validatingwebhookconfigurations,mutatingwebhookconfigurations | grep -i kyverno
kubectl delete validatingwebhookconfiguration <name>      # each kyverno one listed above
# 4. Restore as soon as possible (auto-sync back on; waits for Kyverno and the policies):
scripts/cluster.sh up
```

Afterwards, check that everything running is a release: `scripts/verify-image.sh` on each
image from `kubectl -n <ns> get pods -o jsonpath='{..image}'`.

**Allowlist.** `app-allowed-images` refuses a Pod (or a Deployment, Job...) in an app's
namespaces that runs an image outside the allowlist or another app's image: `kubectl apply`
or Argo CD's sync says `image not allowed in the namespaces of app <app>: <image>`. The
namespace's own app's local build (`<app>:dev`, `<app>:e2e`) is admitted. A refused image
the app really needs is a PR to `deploy/policies/allowed-images.yaml`, never a hand edit.
What ran before the switch keeps running; the reports show it, and a failing pod raises
`RunningPodFailsPolicy` ([Kyverno alerts](#kyverno-alerts)):

```sh
kubectl get policyreport -A -o wide                  # FAIL > 0: an image outside the allowlist ran
```

## Kyverno alerts

Warnings, to the platform's channel; `RunningPodFailsPolicy` is a ticket in the pod's
namespace, so it goes where that app's alerts go. Kyverno runs two admission pods and the provenance
policy fails closed, so Kyverno down (both pods) blocks every new Pod in the apps'
namespaces: a deploy, a scale-up, the replacement for a pod that crashed. What already runs
keeps running. Rules: `deploy/argocd/platform/files/kyverno-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `KyvernoAdmissionControllerDown` | The admission controller hasn't been scraped for 5 minutes: no Pod can be created in an app's namespace | `kubectl -n kyverno get pods`; `kubectl -n kyverno describe pod -l app.kubernetes.io/component=admission-controller` (OOMKilled? its limit is in `deploy/kind/kyverno-values.yaml`); `kubectl -n kyverno logs deploy/kyverno-admission-controller --tail=50` (add `--previous` after a crash) |
| `KyvernoReportsControllerDown` | The reports controller hasn't been scraped for 15 minutes: PolicyReports go stale (both image policies' background results), admission still works | `kubectl -n kyverno get pods`; `kubectl -n kyverno logs deploy/kyverno-reports-controller --tail=50` |
| `KyvernoProvenanceCheckErrors` | Kyverno is up but the provenance policy couldn't run for an admission request in `resource_namespace` (it errored, it didn't refuse): that Pod or rollout was refused. Usually `ghcr.io` unreachable from Kyverno; in one namespace only, maybe a digest that doesn't exist | `kubectl -n <resource_namespace> get events --sort-by=.lastTimestamp \| grep -i -E 'denied\|webhook' \| tail`; `kubectl -n kyverno logs deploy/kyverno-admission-controller --tail=50 \| grep -i -E 'imagedata\|error'`; `scripts/verify-image.sh <ref>` from the laptop |
| `KyvernoWebhookCallsFailing` | The API server got no answer from the provenance webhook (a 30 s timeout, or Kyverno unreachable) and refused the request: no Pod can be created in an app's namespace. Fires beside `KyvernoAdmissionControllerDown` when the pod is down, and before it | As `KyvernoAdmissionControllerDown`; with the pod Ready, it is slow: `kubectl -n kyverno top pod`, and its log for registry or Rekor timeouts |
| `ProvenanceCanaryFailing` | The provenance canary (below) hasn't had a released image admitted for 50 minutes, three runs in a row: the provenance policy is refusing releases, so every new Pod in the apps' namespaces is refused, or the canary itself is broken. The one alert that sees Sigstore (Rekor, TUF) unreachable | The last run's answer: `{kubernetes.pod_namespace="monitoring", kubernetes.container_name=~"kubectl|wait-for-registry"}` in Explore. `ghcr.io:443 still unreachable after 60s`: the cluster's DNS or network is down, not Kyverno. `kyverno-svc.kyverno.svc:443 still unreachable after 60s`: Kyverno isn't serving, `kubectl -n kyverno get pods`, as `KyvernoWebhookCallsFailing`. `our images must be a release digest…`: Kyverno can't verify, `kubectl -n kyverno logs deploy/kyverno-admission-controller --tail=50`, and `scripts/verify-image.sh <ref>` from the laptop (it passing means the laptop reaches Sigstore and Kyverno doesn't: propose a restart, below). `failed calling webhook`: as `KyvernoWebhookCallsFailing`. `forbidden` or anything else: the canary's own Role or policy, `kubectl -n argocd get application provenance-canary` |
| `RunningPodFailsPolicy` | Pod `pod` in `namespace` runs, but `policy` now refuses it: the allowlist (`app-allowed-images`) or the provenance policy (`require-release-provenance`). It was admitted before a policy change narrowed what is admitted or, for provenance, before its image's attestation stopped verifying (found at the 6-hourly re-check). Nothing breaks until it is replaced, and then its replacement is refused: a rollout, a crash, a node drain. Don't roll it yet | Its report: `kubectl -n <namespace> get policyreport -o wide \| grep <pod>`, then `kubectl -n <namespace> get policyreport <name> -o yaml` (the result's `message` names the image). The image should be allowed: a PR to `deploy/policies/allowed-images.yaml`, and the alert clears at the next background scan. It shouldn't: the app ships an allowed image (its release), whose rollout replaces the pod; only then is a restart safe. For the provenance policy, run `scripts/verify-image.sh <image>` from the laptop first. It passes and the report's `message` names a TUF, Rekor or registry error (`failed to initialize TUF client`, `unexpected EOF`): a flake, Kyverno couldn't check the signature and records that as `fail`; it clears at the next re-check (within 6 hours), nothing to do. It fails: it says why the image no longer verifies, and the fix is a new release of the app, never a policy edit |

A pod that is there and not Ready, or in a crash loop: propose
`kubectl -n kyverno rollout restart deploy/kyverno-admission-controller` (or
`deploy/kyverno-reports-controller`). No pod at all: the `kyverno` Application
(`kubectl -n argocd get application kyverno`; An Application that won't sync, above). If
pods must start before Kyverno is back, the break glass is in Admission policy refuses
pods, above. Either `…Down` alert with its pod running and Ready is the scrape: Prometheus's Targets
page (http://prometheus.localhost:8090/targets), `kyverno-svc-metrics` and
`kyverno-reports-controller-metrics`.

Neither `KyvernoProvenanceCheckErrors` nor `KyvernoWebhookCallsFailing` tells Sigstore
(Rekor, TUF) unreachable from an unreleased image: Kyverno counts a signature it couldn't
check as a refusal (`result="fail"`). A release digest refused with `our images must be a
release digest…` is that case: check Kyverno's log, and `scripts/verify-image.sh <ref>`,
which passes for a release. `ProvenanceCanaryFailing` is the alert for it. The background
re-check records it the same way, so a Sigstore flake can raise `RunningPodFailsPolicy` for
a pod that is fine (its row, above).

**The provenance canary** asks that question every 15 minutes: CronJob `provenance-canary`
in `monitoring` (`deploy/kind/provenance-canary.yaml`) asks the API server, as a server-side
dry-run, to admit a Pod with a real release (links' shortly v0.7.2) in the namespace
`provenance-canary`. Nothing is created, and that namespace refuses any Pod that isn't a
dry-run. Before it asks, its init container `wait-for-registry` waits up to 60s in all for
`ghcr.io:443`, then Kyverno's webhook Service `kyverno-svc.kyverno.svc:443`, to take a
connection, so the run a laptop wake starts doesn't ask before the network is back or before
Kyverno serves again (PT-212: a run 5s before Kyverno was Ready got `failed calling webhook
... connect: connection refused`); still unreachable after 60s, the run fails with
`ghcr.io:443 still unreachable after 60s` or `kyverno-svc.kyverno.svc:443 still unreachable
after 60s` in that container's log. The ask has 45s a request (`--request-timeout`, which
a pod's kubectl drops without the kubeconfig in the canary's ConfigMap), past the webhook's
own 30s, so a webhook that never answers fails the run within about 2 minutes. Both bounds
run on the monotonic clock, so a laptop sleep doesn't count toward them. The Job's
`activeDeadlineSeconds` counts wall-clock time, sleeps included, so it is only a 12-hour
backstop: at 120s, a run the laptop slept through failed on the wake with
`DeadlineExceeded` (PT-357). A run that fails has the API server's answer in its log, or
`Client.Timeout exceeded` when the API server itself didn't answer in 45s; the
Job is gone after 10 minutes, its log stays in the logs. No log and a Job still active: its
pod can't start (`describe` it), and it holds the next runs back until the backstop. After
the fix is merged, propose deleting that Job, which keeps its old pod template:

```sh
kubectl -n monitoring get cronjob provenance-canary     # LAST SCHEDULE, and jobs below
kubectl -n monitoring get jobs -l app.kubernetes.io/name=provenance-canary
# In Explore (VictoriaLogs): every run's answer, admitted or refused, and a wait that ran out
{kubernetes.pod_namespace="monitoring", kubernetes.container_name=~"kubectl|wait-for-registry"}
```

Kyverno keeps a verified image for an hour, so a run can pass for up to an hour after
Sigstore became unreachable, as a pod of an image verified in that hour would. The alert
follows 50 minutes after the last run that passed.

## The front door

One Gateway, `front-door` in namespace `gateway` (Envoy Gateway, `deploy/kind/gateway/gateway.yaml`),
routes by hostname on two listeners: `http` for the apps (the laptop's port 8080, e.g.
http://aipostit.localhost:8080; each app's values name its hostnames) and `tools` for
Argo CD, Grafana, Prometheus, Alertmanager and Headlamp (port 8090), and for an app that is a tool:
its values set `gateway.sectionName: tools` and the listener names its namespace
(`servicemonitor-ops` so far). The proxies' Service, `front-door` in
`envoy-gateway-system`, is a LoadBalancer, as on a cloud: cloud-provider-kind
(`shortly-cloud-provider-kind`, beside the kind node) gives it an address on the kind
network, served by its own Envoy container (`kindccm-bc824800b87d`, named from the
Service), and the Gateway takes that address. Two small forwarder containers,
`shortly-front-door-8080` and `-8090`, carry the laptop's ports to that load balancer by its
name; they restart with Docker, so there is no port-forward to keep alive. The path is
browser → forwarder → load balancer → node → proxy → app.
The `tools` listener has no login of its own: the forwarders listen on 127.0.0.1 only.

The Gateway is the user path; probes and Prometheus go around it. So a broken front door
looks like **traffic dropping**, not errors: no alert fires on the pods. The proxies' own
metrics show it (the dashboard below); alerts watch the proxies, the controller and the
Gateway ([the front door is down](#the-front-door-is-down)), the routes' status
([a route with no backend](#a-route-with-no-backend)), and each hostname, asked for
through the proxies every minute as a user would
([a hostname the front door doesn't serve](#a-hostname-the-front-door-doesnt-serve)).

```sh
docker ps --filter name=shortly-front-door                     # two, Up
docker ps --filter name=shortly-cloud-provider-kind --filter name=kindccm # the load balancer: both Up
kubectl -n envoy-gateway-system get svc front-door             # LoadBalancer, with an EXTERNAL-IP
kubectl -n gateway get gateway front-door                      # PROGRAMMED True, ADDRESS the EXTERNAL-IP
kubectl get httproute -A
kubectl -n <ns> get httproute <app> -o jsonpath='{.status.parents[0].conditions}'   # Accepted, ResolvedRefs
kubectl -n envoy-gateway-system get pods                       # envoy-gateway (controller) and the proxy
kubectl -n envoy-gateway-system logs deploy/envoy-gateway --tail=50
```

| What you see | Cause | Fix |
| --- | --- | --- |
| Nothing answers on 8080 or 8090 | A forwarder isn't running: usually its port was taken by an old `kubectl port-forward` | `scripts/cluster.sh create` recreates them, and says which process holds the port; stop that one |
| Nothing answers on 8080 or 8090, forwarders Up, `curl` gets a reset or `Connection refused` | No load balancer: `kindccm-bc824800b87d` isn't running, so the forwarders' name doesn't resolve. cloud-provider-kind is down, or still making it (it looks every 30 s) | `docker ps -a --filter name=shortly-cloud-provider-kind --filter name=kindccm`; `docker logs --tail 50 shortly-cloud-provider-kind`. `scripts/cluster.sh create` starts it again; it makes the load balancer within a minute |
| Service `front-door` `EXTERNAL-IP` `<pending>`; Gateway not `Programmed`, `AddressNotAssigned` | The Gateway's address is its load balancer's, and there is none: cloud-provider-kind isn't running (on kind), or the cluster has no LoadBalancer implementation | As above. The proxies keep serving whatever reaches them meanwhile |
| Gateway not `Programmed` | The controller is down, or the EnvoyProxy/GatewayClass is invalid | The controller's logs; `kubectl get gatewayclass envoy -o yaml` |
| Route not `Accepted`, `NotAllowedByListeners` | Its namespace lacks the `easypeasyops.github.io/app` label the `http` listener selects (a namespace Argo CD hasn't synced since the label was added) | `kubectl get ns -l easypeasyops.github.io/app`. Missing: sync the Application, which labels its namespace (`kubectl -n argocd patch application <app>-<env> --type merge -p '{"operation":{"sync":{}}}'`). The same missing label also takes the namespace out of the admission policies and the `backup-bucket` store |
| Route with `sectionName: tools` not `Accepted`, `NotAllowedByListeners` | The `tools` listener admits namespaces by name, and this one isn't listed | Add the namespace to the listener's `values` in `deploy/kind/gateway/gateway.yaml` (and `TOOL_APP_NAMESPACES` in `tests/test_front_door.py`), in a PR |
| Route not `Accepted` otherwise | Its `hostnames` conflict with another route's | One hostname per app and environment |
| `ResolvedRefs: False` | The route points at a Service or port that doesn't exist | `kubectl -n <ns> get svc`; the route's `backendRefs` |
| The Service answers in-cluster, through the Gateway it doesn't | The proxy can't reach the pods: the app's NetworkPolicy doesn't admit `envoy-gateway-system` | The app's `networkPolicy` values |

**Dashboard:** http://grafana.localhost:8090/d/front-door (Front door). Per route (an
HTTPRoute, so an app and its environment): request rate, 5xx share, latency and healthy
backends, for the requests that reached a backend. Per listener (`http-10080` is `http`,
the users' port 8080; `http-8081` is `tools`): every answer, and the ones the proxy gave
itself, which no app's metrics show: 5xx for a route with no backend, 404 for a hostname
no route matches. A route with no backend has no Envoy series of its own: it drops off
"Healthy backends", and is listed under "Routes with no backend", from its status The row "Probes"
has each hostname as a user would have it, every minute, whether or not anyone asks.

**Deploy marks:** a blue mark (annotation "Deploys") at the minute an Argo CD Application's
sync deployed a new revision; hover for the Application and the revision: a commit's short
SHA, or the start of a chart's digest. An app's Application (`<app>-<env>`) is marked for
each source that moved: its chart (a pin), its values repo (a release), the platform's
`deploy/app-namespace`. A merge to `main` that changes no Application's manifests syncs
nothing and marks nothing. kube-state-metrics reads the revisions from each Application's
last sync (`argocd_application_synced_revision_info` for one source,
`argocd_application_synced_revisions_info` for several, `source` the source's index;
`deploy/kind/monitoring-values.yaml`):
Argo CD's own metrics carry none. Not marked: an Application's first sync, a deploy in the
first minutes after a sleep, and a move back to a revision it had in the 5 minutes before.
No marks at all: is kube-state-metrics exporting them (`kubectl -n monitoring logs
deploy/kube-state-metrics`)? An app's SLO dashboard (service chart 1.3.0 on) has the same
marks for the environment it shows, its Application only.

Prometheus scrapes the proxies (job `envoy`) and the controller (job `envoy-gateway`):
http://prometheus.localhost:8090/targets. The proxies count every request they answer,
the ones that never reached an app included; a route's series (`envoy_cluster_*`) carry
`route_namespace` and `route`, the HTTPRoute's namespace and name.

### The front door is down

To #platform-alerts. Rules: `deploy/argocd/platform/files/front-door-rules.yaml`. With
the pod gone the stack's `TargetDown` has no target left to be down, so the first two read
`absent(up{job=...} == 1)`. The Gateway's two read its status, which kube-state-metrics
exports as `gateway_status_condition{gateway_namespace, gateway, type, reason}` and
`gateway_listener_accepted{gateway_namespace, gateway, listener, reason}` (1 True, 0
False; `deploy/kind/monitoring-values.yaml`).

| Alert | Means | First look |
| --- | --- | --- |
| `FrontDoorDown` (critical) | No proxy (job `envoy`) scraped for 3 minutes: every app and tool is unreachable from outside | `kubectl -n envoy-gateway-system get deploy,pods -l app.kubernetes.io/component=proxy`; `kubectl -n envoy-gateway-system describe pod -l app.kubernetes.io/component=proxy` (OOMKilled? its limit is the EnvoyProxy's, `deploy/kind/gateway/gateway.yaml`); `kubectl -n gateway get gateway front-door` |
| `FrontDoorControllerDown` (warning) | No controller (job `envoy-gateway`) scraped for 10 minutes: what runs keeps serving, but no Gateway or route change reaches the proxies, and a proxy that goes is not replaced | `kubectl -n envoy-gateway-system get pods`; `kubectl -n envoy-gateway-system logs deploy/envoy-gateway --tail=50` (add `--previous` after a crash) |
| `FrontDoorGatewayNotProgrammed` (warning) | The Gateway (named, with the condition's reason) hasn't been `Accepted` or `Programmed` for 5 minutes: changes don't reach the proxies, or no proxy serves it (then `FrontDoorDown` fires too) | `kubectl -n gateway get gateway front-door -o jsonpath='{.status.conditions}'`; "Gateway not `Programmed`" in the table above |
| `FrontDoorListenerNotAccepted` (warning) | A listener (named, with its reason) hasn't been `Accepted` for 5 minutes: no route attached to it is served | `kubectl -n gateway get gateway front-door -o jsonpath='{.status.listeners}'`; the listener in `deploy/kind/gateway/gateway.yaml`; the controller's logs |

The controller makes the proxy's Deployment: a proxy Deployment that is gone with the
controller up comes back within seconds, so `FrontDoorDown` with no proxy Deployment
means the controller is down too (fix that first) or the Gateway isn't `Programmed` (the
table above). No controller pod at all: the `envoy-gateway` Application
(`kubectl -n argocd get application envoy-gateway`; An Application that won't sync,
above). Either alert with its pod running and Ready is the scrape: Prometheus's Targets
page (http://prometheus.localhost:8090/targets), `envoy` and `envoy-gateway`.

### The access log

The metrics count what the proxy answered itself; its access log says which request: one
JSON line per request (`telemetry.accessLog` on the EnvoyProxy, `deploy/kind/gateway/gateway.yaml`)
in VictoriaLogs ([Logs](#logs)), container `envoy` in `envoy-gateway-system`. Fields:
`request_id`, `method`, `authority` (the hostname), `path` (never the query string),
`response_code`, `response_flags`, `response_code_details`, `duration_ms`, `upstream_host`
(the pod it went to; none when the proxy answered itself) and `route_name` (`httproute/<namespace>/<name>/rule/<n>/...`).

`request_id` is the `X-Request-ID` the proxy generated for the request (it ignores one a
client sends); the app keeps it and logs it as `request_id` too. So one query finds the
request at the door and in the app, and a request with a door line but no app line stopped
at the door.

Without typing a query: the **Request trace** dashboard
(http://grafana.localhost:8090/d/request-trace, `files/request-trace-dashboard.json` in
`deploy/argocd/platform`). Narrow the door's requests by **Host contains** and **Path
contains**, click a `request_id`, and the panels below show every line that request logged;
or paste an ID into **Request ID**. An older request: widen the time range.

```
# One request, at the door and in the app (any namespace)
request_id:="<id>"
# What the proxy answered 503 (a route with no backend: direct_response, no flag): which host and path
{kubernetes.pod_namespace="envoy-gateway-system", kubernetes.container_name="envoy"} response_code:=503 | fields _time, authority, path, response_flags, response_code_details, route_name
# Hostnames no route matches (404, NR)
{kubernetes.pod_namespace="envoy-gateway-system", kubernetes.container_name="envoy"} response_flags:=NR | stats by (authority) count() requests
# The door's 5xx per route and why, over a day
_time:1d {kubernetes.pod_namespace="envoy-gateway-system", kubernetes.container_name="envoy"} response_code:~"^5" | stats by (route_name, response_flags) count() requests
```

| Flag | Means |
| --- | --- |
| `-`, with `response_code_details` `direct_response` | The proxy answered itself, no pod was tried: [a route with no backend](#a-route-with-no-backend) (503 when its Service has no ready pod) |
| `UH` | No healthy upstream (503). Not what a Service with no ready pod gives: Envoy Gateway programs that route to answer directly, the row above |
| `UF` | Connecting to the pod failed (503): the pod died, or its NetworkPolicy doesn't admit `envoy-gateway-system` |
| `NR` | No route for this hostname or path (404) |
| `UT` | The pod didn't answer within the route's timeout (504) |
| `UC` / `DC` | The pod / the client closed the connection mid-request |

### A route with no backend

`FrontDoorRouteWithoutBackend` (a ticket, to #platform-alerts): for 5 minutes an HTTPRoute
has had no backend to send to. Envoy Gateway programs a route whose Service has no ready
pod to answer 503, and one whose Service doesn't exist 500: the proxy answers **itself**.
The requests never reach the app: its own metrics and alerts stay quiet, which is why this
one is the platform's, an app's route included (the app's channel doesn't get it: its own
alerts on its pods say why they are gone).

The message names the route, `<namespace>/<name>`, and the reason: `EndpointsNotFound` (no
ready pod) or `BackendNotFound` (no Service). It needs no traffic: Envoy counts these
answers per listener only, so the alert reads the route's status instead, which
kube-state-metrics exports as `gateway_httproute_status_condition{route_namespace, route,
type, reason}` (1 for True, 0 for False; `deploy/kind/monitoring-values.yaml`). The same
from the cluster:

```sh
# Routes with no backend to send to (EndpointsNotFound: no ready pod; BackendNotFound: no Service)
kubectl get httproute -A -o json | jq -r '.items[]
  | select(any(.status.parents[]?.conditions[]?;
      (.type == "BackendsAvailable" or .type == "ResolvedRefs") and .status == "False"))
  | "\(.metadata.namespace)/\(.metadata.name)"'
kubectl -n <ns> get deploy,rollout,pods        # none Ready: why? (crash loop, scaled to 0, a failed release)
kubectl -n <ns> get endpointslices             # the Service's ready addresses
```

On the dashboard the route is under "Routes with no backend" and has dropped off "Healthy
backends"; "Answered by the proxy itself" shows whether anyone asked for it, and since
when. Then it is the app's incident (its runbook): the pods have to come back. For an
Argo CD or monitoring route (`tools`), it is the platform's own pod. The alert resolves
once the route's status says it has a backend again. No alert and no series at all:
kube-state-metrics isn't exporting them (`kubectl -n monitoring logs deploy/kube-state-metrics`).

### A hostname the front door doesn't serve

`FrontDoorProbeFailing` (a ticket, to #platform-alerts): for 5 minutes, every request for a
hostname through the Gateway got no 2xx. The blackbox exporter (`monitoring`,
`deploy/kind/blackbox-exporter-values.yaml`) asks every minute for each hostname in
`appFrontDoorProbes` (`apps/front-door-probes.yaml`, the apps': `/healthz`, on the `http`
listener) and `frontDoorProbes` (`deploy/argocd/platform/values.yaml`, each tool's health
page, on `tools`; Headlamp's index, only with `components.headlamp`). It sends the request to the proxies' Service
as an HTTP proxy request, so it takes the listener, the route and the app's NetworkPolicy
that a user's request takes, and it needs no traffic: a quiet app with a broken route burns
no SLO budget, and its pods' probes and scrapes go around the Gateway.

The message names the hostname and the listener. The dashboard's "Probes failing now" has
the status it got. To see one probe in full (the request, the answer, the timings):

```sh
kubectl -n monitoring port-forward svc/blackbox-exporter 9115 &
curl -s 'http://localhost:9115/probe?module=front_door_http&target=http://aipostit.localhost/healthz&debug=true'
# a tool: module=front_door_tools, e.g. target=http://grafana.localhost/api/health
```

| Status it got | Cause | Fix |
| --- | --- | --- |
| 0 (no answer within 5 s) or 503, with the app's pods Ready and no `FrontDoorRouteWithoutBackend` | The proxy can't reach the pods: the app's NetworkPolicy doesn't admit `envoy-gateway-system` (the last row of the table above) | The app's `networkPolicy.httpFrom` |
| 404, and "404 for no route" rises | No route on that listener has the hostname: the route isn't `Accepted`, or names another hostname or listener | The table above, from `kubectl get httproute -A` |
| 503 or 500, and `FrontDoorRouteWithoutBackend` fires too | The route has no backend: that alert names the route | [A route with no backend](#a-route-with-no-backend) |
| Every hostname at once | The proxies: with none running, `FrontDoorDown` fires and holds these back (an inhibit rule); with them running, the exporter's way to them | [The front door is down](#the-front-door-is-down); `kubectl -n envoy-gateway-system get pods,svc` |
| Another 4xx or 5xx | The app answered: its `/healthz` fails through the Gateway as well as for the kubelet | The app's runbook |

No series at all for a hostname: the exporter is down or Prometheus doesn't scrape it (the
stack's `TargetDown` fires for job `front-door`; http://prometheus.localhost:8090/targets).
A hostname an app adds or drops must be added to or dropped from `appFrontDoorProbes` in
the same change: `scripts/check-apps.py` fails CI until they agree. That file is a values
file of the platform chart that the root Application adds (`deploy/argocd/root/templates/platform.yaml`),
kept in `apps/` so that registering an app doesn't run the app e2e.

What it can't see: the two forwarder containers on the laptop (`shortly-front-door-8080`
and `-8090`) and the load balancer (`kindccm-bc824800b87d`), all outside the cluster, which a
user's request passes first. A probe that passes while the browser gets nothing on 8080 or
8090 is one of the first two rows of the table above.

## Network policies

Every app namespace starts with `default-deny-ingress` (`deploy/app-namespace/`, a source
of each app's Application): a pod receives traffic only if a policy lets it in. The service
chart writes the app's own policies from its values. A blocked connection **times out**
rather than being refused, so it looks like a slow network, not an error; Prometheus shows
the target `down` with `context deadline exceeded`.

```sh
kubectl -n <ns> get networkpolicy
kubectl -n <ns> describe networkpolicy <name>     # what the pods may receive and send
kubectl -n <ns> get pods --show-labels             # policies select by label: check them
```

Don't delete a policy to "see if it helps". Check labels first: almost every case is a
selector that no longer matches, a pod's or a namespace's.

## Slack alerts

Alertmanager posts to every channel with one Slack bot token (a Slack app's, through
`chat.postMessage`). The token is a secret (anyone holding it can post as the bot): it lives
in macOS Keychain and in the store, as the key `bot-token` of the Secret `alertmanager-slack`
in `secret-store`, never in git, chat or a ticket. The ExternalSecret in
`deploy/secrets/alertmanager-slack.yaml` copies it into `monitoring`, where Alertmanager
mounts it. The channels are in git, one receiver each (`deploy/kind/monitoring-values.yaml`):

| Receiver | Channel |
| --- | --- |
| `platform` | #platform-alerts |
| `apps` | #<app>-alerts-<env>, every app's (below) |

**A new cluster gets Slack by itself.** Slack is on unless `SLACK=0` (and with
`MONITORING=0`, which has no Alertmanager). With it on, every `scripts/cluster.sh up` copies
the token from Keychain into the store (`scripts/lib/slack.sh`) and switches on the
platform's `components.slack`. **No token in Keychain or the store is an error**: `up`
brings up everything else with Slack left out (the ExternalSecret and Alertmanager's mount
of its Secret), then exits non-zero and says what to do: load the token (below) and run `up`
again, or run `SLACK=0 scripts/cluster.sh up`. With `SLACK=0`, Slack is left out without a
word and alerts stay in Alertmanager; apps' CI runs that way (`reusable-kind-e2e.yml`).

**Set up the Slack app, once**, in a terminal:

```sh
scripts/setup-slack-app.sh
```

It copies the app's manifest (`deploy/slack/app-manifest.yaml`, named from `platform.yaml`'s
`prefix`: its name, the scopes
`chat:write`, `chat:write.public`, `channels:manage` and `channels:read`, token rotation off)
to the clipboard and opens Slack's **Create New App** page. There: From an app manifest, the workspace, paste it in the YAML tab,
Create, **Install to Workspace**, Allow. Then copy the **Bot User OAuth Token** (`xoxb-…`, on
OAuth & Permissions) and paste it at the script's prompt (not shown). Slack lets no script do
those two clicks or read the token. The script hands it to `scripts/load-slack.sh`, which
asks Slack whose token it is (`auth.test`), saves it in Keychain and copies it into the
cluster if one is up. With `chat:write.public` the bot posts in a public channel without
being added to it; a private channel needs the app added (the channel's name, Integrations,
Add apps). `channels:manage` lets `new-app.py` create a new app's channels; it also lets the
token rename and archive public channels, one more reason it stays a secret. `channels:read`
lets it find an existing channel's ID by its name, to invite people into it. A scope added
to the manifest reaches the app by pasting it on the app's **App Manifest** page, then
**Reinstall to Workspace**; the token stays the same. Its scopes, without printing it:
`security find-generic-password -s easypeasyops-slack-bot-token -w | sed 's/^/Authorization: Bearer /' | curl -s -D - -o /dev/null -X POST -H @- https://slack.com/api/auth.test | grep -i x-oauth-scopes`.

A replaced token reaches Alertmanager within the hour (the ExternalSecret's refresh); check
with `kubectl -n monitoring get externalsecret alertmanager-slack` (Ready `True`). If the
token leaks, revoke it in Slack first (OAuth & Permissions, **Revoke All OAuth Tokens**, then
reinstall), then save the new one with `scripts/load-slack.sh` (it asks for it). **A new
app's channels:** `new-app.py staging` creates the public channels #<app>-alerts-staging and
#<app>-alerts-prod with the bot's token from Keychain (one that exists is kept), and its
platform PR adds the app to the three `apps` routes of `deploy/kind/monitoring-values.yaml`
(`tests/test_alerting.py` checks they agree), so the `apps` receiver posts there (below)
once it merges. Into both channels, new or already there, it invites two lists of Slack
member IDs (`slack.invite`), merged: the platform's, `platform.yaml`'s `slack.invite`, invited to
every app's channels, and the app's own, `apps/<app>/deploy/alerts.yaml` in the app's checkout
(none without the file). So the channels are in those people's sidebars with no click.
Someone already in counts as done, so rerunning `staging` invites whoever was added to a
list: the invites come first, so they happen even when the rerun then stops at an unchanged
digest. Removing someone from a list doesn't remove them from a channel. The bot can invite
only into a channel it is in, as it is in those it created: a channel made by hand stops it
until the bot is invited there (`/invite @easypeasyops-alerts`). A member ID: Slack,
the member's profile, ⋮, Copy member ID. With `--local`, or with no token, it lists the app
in `apps/unrouted-apps.yaml` (`unroutedApps`, with why) and prints the step instead: create
both channels, then, in one PR, add the app to the three routes by hand and take it off that
list. **An app added by hand can't skip its routes** (PT-298): CI's `apps` job
(`scripts/check-apps.py`) fails every `<app>-<env>` that the three `apps` routes don't name,
unless the app is in `unroutedApps`, and fails a listed app the routes do name; an ops
environment (`<app>-ops`) is the platform's and is never routed. **A removed app leaves the
routes too** (PT-355): the PR that deletes `apps/<app>/` takes the app out of all three, or
the same job fails and names it. A Slack refusal
(`missing_scope`: the scopes above) stops it before anything else. A name Slack has taken
by an archived or private channel stops it too: unarchive it or make it public, then rerun,
or every send to it fails. Any other new
channel is a receiver in `deploy/kind/monitoring-values.yaml` naming it: no new secret, and
no step in Slack for a public channel.

**Without Keychain** (Linux), load the store by hand; `up` keeps what it finds there:

```sh
read -rs token   # paste the token, then Enter
printf %s "$token" | kubectl -n secret-store create secret generic alertmanager-slack \
  --from-file=bot-token=/dev/stdin --dry-run=client -o yaml \
  | kubectl apply --server-side --field-manager=slack-bot-token -f -
unset token
```

**Where alerts go** (`deploy/kind/monitoring-values.yaml`, checked by
`tests/test_alerting.py`). **Every listed app** (PT-99, PT-235): its rules' alerts (severity `page` or
`ticket`) in `<app>-prod` or `<app>-staging`, and Argo CD's alerts on its Application
`<app>-<env>`, go to the `apps` receiver, which picks the channel #<app>-alerts-<env> from
the namespace or the Application's name. Grouped by alert and environment, repeated every 4
hours while firing, and a message when it resolves. Titled "<alert> in <namespace>"; a page
is red and, in prod, notifies the channel (`@channel`); a ticket is yellow and doesn't.
While a page fires for an SLO in a namespace, its ticket there is held back (inhibited). The
stack's own warning and critical alerts on an app's pods stay on `null`: the app's rules
cover them. Only the apps listed in the routes, the ones whose channels exist: an app not
listed keeps its alerts in Alertmanager (`staging`, `pager`, `tickets`), and no send fails.
A listed app's channel must exist (public, so the bot needs no invite): if it doesn't, or
it is deleted later, Slack refuses every post (`channel_not_found` in Alertmanager's log),
the alert reaches no one, and the stack raises `AlertmanagerFailedToSendAlerts` (warning) and
`AlertmanagerClusterFailedToSendAlerts` (critical) in #platform-alerts: create the channel,
or take the app off the list (PT-235). Alertmanager's failure metric names no receiver, so
those alerts can't tell an app's missing channel from the platform's. The ops namespaces
(`servicemonitor-ops`, `dbcanary-ops`, `deploybot-ops`) stay out of it: their alerts stay in Alertmanager
(`pager`, `tickets`).

**When Slack refuses Alertmanager's posts**, the stack's own alerts say so. They go to
#platform-alerts too, which is no help when the token is broken. They
are also listed in `/api/problems`, so the on-call check sees them (PT-258).
`tests/test_alerting.py` checks that `defaultRules` keeps them on.

| Alert | Means | First look |
| --- | --- | --- |
| `AlertmanagerFailedToSendAlerts` (warning) | Over 1% of one integration's sends (`integration="slack"`) failed over 15 minutes, for 5 minutes. Slack's refusals (`ok: false`) count. The metric names no receiver or channel, so this can't tell a revoked token from a missing channel | `kubectl -n monitoring logs alertmanager-kps-alertmanager-0 -c alertmanager \| grep -i slack`. `invalid_auth` or `token_revoked`: a new token, `scripts/load-slack.sh` (Set up the Slack app, once, above). `channel_not_found` or `not_in_channel`: the channel (A new app's channels, above) |
| `AlertmanagerClusterFailedToSendAlerts` (critical) | The same, across every Alertmanager replica (one here): nothing reaches Slack | The same |

The platform's own alerts go to #platform-alerts: `ArgoCDDown`, and Argo CD's alerts on the
platform's Applications (projects `platform` and `apps`), titled "on <Application>". All
tickets: yellow, never `@channel`. So does the front door's `FrontDoorRouteWithoutBackend`
(The front door, above), whichever app's route it is about: its message names the route. So do the stack's own `warning` and `critical` alerts (a
crash loop, a volume filling up, a target down, a failed rule evaluation) on the platform's
namespaces, or on none (`KubeAPIDown`): titled "in <namespace>", red when critical, with the
alert's description and the upstream runbook. The namespaces are listed in the route; a new
platform namespace is added there (`tests/test_alerting.py` fails until it is). The stack's
`info` alerts stay on `null`; `Watchdog` goes to the laptop (When alerting itself is down,
below).

**The links under a firing message** (`links-slack.tmpl`, both channels), after the
runbook: **Query**, the alert's expression in Prometheus at the moment it fired; **Logs**,
Explore on VictoriaLogs with its namespace's lines (`exported_namespace` or
`route_namespace` where it has one), from an hour before it fired to half an hour after
(Argo CD's alerts, which name only an Application: Argo CD's lines naming it);
**Dashboard**, where the rule has a `dashboard_url` annotation, a path under Grafana's
address (the front door's: `/d/front-door`; the node alerts: Node Exporter / Nodes), and on
an SLO alert, the dashboard below;
**Silence**, a new silence filled in with the group's labels. A resolved message keeps only
the runbook. They open on the laptop only (`*.localhost:8090`).

**Why an SLO alert fires, and when it will clear:** http://grafana.localhost:8090/d/slo-alert
(`files/slo-alert-dashboard.json` in `deploy/argocd/platform`). Pick the namespace, the SLO
and the severity; a Slack link fills them in. An SLO alert has two ways to fire, a graph
each: a long window (is it big enough?) and a short one (is it still happening?) against one
limit. It fires when both lines of a graph stay over the limit, with at least 5 bad requests
in its long window (a ticket also needs the SLO spec's `min_ticket_events`, where set), and
clears when neither graph meets that. **What to do**, at the top:

- **Still happening: look into it.** In the last 10 minutes (a page) or hour (a ticket), the
  share of bad requests was over the alert's limit.
- **Recovering: wait.** It was not: the alert only waits for its windows to empty. No requests
  at all reads as recovering too, so check that the app gets traffic.
  **Clears at the latest** says until when, if nothing goes over the limit again: 30 minutes
  after the last time for a page, 6 hours for a ticket. A time that keeps moving later is a
  problem that keeps coming back. After a gap in the data (the laptop slept) it can be too
  early: what went wrong in the gap is in the windows, but not in this time.

The bar below shows when it was pending and firing. The app's own SLO
dashboard has the budget and the traffic behind it.

**Test the route end to end** (posts to the real channels: say so there first). An alert sent
by hand, which resolves itself after its end time:

```sh
amtool --alertmanager.url=http://alertmanager.localhost:8090 alert add ShortlyTest \
  namespace=shortly-staging severity=ticket \
  --annotation=summary="Test alert, please ignore" --end="$(date -u -v+5M +%Y-%m-%dT%H:%M:%SZ)" \
  --generator-url='http://prometheus.localhost:8090/graph?g0.expr=up%7Bnamespace%3D%22shortly-staging%22%7D&g0.tab=1'
```

It reaches #shortly-alerts-staging after `group_wait` (30 s), and a resolved message about
5 minutes after the end time. Its links open `up{namespace="shortly-staging"}` at the
moment it fired, shortly-staging's logs around then, and a silence for it. `namespace=<app>-prod severity=page` tests a prod channel
and its `@channel`. Nothing arrives: `kubectl -n monitoring logs alertmanager-kps-alertmanager-0
-c alertmanager | grep -i slack` (`invalid_auth` or `token_revoked` is a revoked token: save a new
one, above; `not_in_channel` or `channel_not_found`: add the app to that channel).

**Silence** a known alert while you work on it: Alertmanager's UI
(http://alertmanager.localhost:8090, New Silence) or `amtool silence add alertname=<name>
namespace=<ns> --duration=2h --comment="<why>"`.

**Which alerts fire now**, read only (PT-313): `scripts/alerts-firing.sh [<namespace>]`.
It reads Alertmanager's active, unsilenced alerts through the API server proxy (no
port-forward, no write) and prints each one's name, namespace, severity and since when,
oldest first; `KUBE_CONTEXT` picks the cluster (default `kind-shortly`). `Watchdog` always
fires, with no namespace: seeing it means Alertmanager answered. With a namespace,
`no alerts firing in <namespace>` after a fix is the proof the incident skills
(`/platform-rollback`, `/platform-pod-refused`, `/platform-request-trace`) quote, beside
their log query: it covers what isn't HTTP (CronJobs, databases, certificates).

## When alerting itself is down

If Prometheus or Alertmanager is down, no alert can say so: a quiet channel looks the same as
a healthy cluster. A dead man's switch on the laptop, outside the cluster, says so (PT-14).

**How it works.** Prometheus fires `Watchdog` all the time. Alertmanager sends it about
every 2 minutes (a repeat waits for the next group interval) to the `watchdog` receiver (`deploy/kind/monitoring-values.yaml`): a webhook to
`http://host.docker.internal:9095/`, the name Docker Desktop gives the laptop, which pods
resolve through CoreDNS and the node's resolver. On the laptop, `scripts/watchdog-receiver.py`
listens on 127.0.0.1:9095 as the launchd agent `com.easypeasyops.watchdog-receiver`. After
**10 minutes of awake time** with the cluster up and no ping, it posts "Alerting is down" to
#platform-alerts and shows a macOS notification, once; the next ping posts "Alerting is
back". It reads Slack's token from Keychain (`easypeasyops-slack-bot-token`, as
`scripts/lib/slack.sh`).

- **A laptop sleep raises nothing**: the silence is counted on the Mac's awake clock
  (`CLOCK_UPTIME_RAW`), which stops while it sleeps. After a wake the pods have 10 awake
  minutes to ping again.
- **A cluster that is down raises nothing**: every 30 s the receiver checks that kind's node
  container, `shortly-control-plane`, runs. When it doesn't (`scripts/cluster.sh down`
  deletes it; Docker stopped) the watch disarms, and the first ping after the cluster is
  back arms it again, however long `up` takes. The receiver starts disarmed too.
- **Not caught**: a cluster that comes up and never pings once, and Docker itself stopping.
  Alertmanager failing to reach Slack while it still pings (a broken token) isn't this
  watch's to catch: `AlertmanagerFailedToSendAlerts` fires and is listed in `/api/problems`
  (When Slack refuses Alertmanager's posts, above). With the receiver stopped, the same
  alert fires for the failed pings and goes to #platform-alerts. In CI and on a cloud nothing
  listens and the name doesn't resolve: the pings fail there. There, the step "Alertmanager
  delivers the Watchdog" checks delivery instead (A platform PR's app e2e, below).

**Is alerting alive?** The state file, for people and for the on-call check (PT-227):

```sh
cat ~/.local/state/easypeasyops/watchdog.json
```

`last_ping` is the last ping's time (UTC), `checked` when the receiver last looked (every
30 s: an older one means the receiver itself isn't running), `cluster_up` whether kind's node
ran then, `alarm` whether "Alerting is down" is raised. Alerting is alive when `last_ping`
is under 10 minutes old.

**Install**, or update after a change to the script or `scripts/watchdog-receiver.plist`
(idempotent; it copies the script to `~/.local/share/easypeasyops/`, so the checkout can
change under it; `--dry-run` prints the plist instead, its names from `platform.yaml`'s
`prefix`):

```sh
scripts/install-watchdog-receiver.sh
```

**Check** it runs and is pinged: `launchctl print gui/$(id -u)/com.easypeasyops.watchdog-receiver
| grep -E 'state|pid'`, the state file above, and its log,
`~/Library/Logs/easypeasyops/watchdog-receiver.log`.

**Stop** it (until the next install; the plist stays, so it starts again at login), or
remove it for good:

```sh
launchctl bootout gui/$(id -u)/com.easypeasyops.watchdog-receiver
rm ~/Library/LaunchAgents/com.easypeasyops.watchdog-receiver.plist  # for good
```

## Platform secrets

The source of every platform secret is a Secret in namespace `secret-store`
(`deploy/secrets/`); External Secrets copies each to where it is used, and nothing is in git.

| Store Secret | Made by | Copied to |
| --- | --- | --- |
| `grafana-admin` | `cluster.sh create`, from Keychain (`easypeasyops-grafana-admin`), or new and saved there; immutable (PT-204) | `monitoring` (Grafana's admin login) |
| `grafana-viewer` | `cluster.sh create`, from Keychain (`easypeasyops-grafana-viewer`), or new and saved there; immutable (PT-345) | `monitoring` (Grafana's read-only login `viewer`), only where `up` or `install` found it in the store (`components.grafanaViewer`) |
| `seaweedfs-s3` | `cluster.sh create`, from the bucket's volume (The backup bucket, below) | Each app database's `<release>-db-backup` and the drills' `drill-backup`, through the `backup-bucket` store; the copy job's `backup-copy` in `backups`, through the `backup-copy` store |
| `backup-copy` | `cluster.sh up`, from Keychain (`scripts/load-backup-copy.sh`; The backup copy, below) | `backups` (the copy job: the writer's key) and `restore-drill` (the drill from the copy: the reader's key), through the `backup-copy` store, which no app's namespace may use |
| `argocd-github-login` | `cluster.sh up`, from Keychain (`scripts/load-github-login.sh argocd`; Signing in to the tools, above) | `argocd`, through the `argocd-github-login` store, which reads this one Secret, only with `components.githubLogin` |
| `grafana-github-login` | The same, `scripts/load-github-login.sh grafana` | `monitoring`, only with `components.githubLogin` |
| `grafana-github-app` | `cluster.sh up`, from Keychain (`scripts/load-grafana-github-app.sh`; GitHub in Grafana, above) | `monitoring` (Grafana's GitHub data source: the App's ID, its installation's ID and its private key), only with `components.grafanaGithub` |
| `alertmanager-slack` | `cluster.sh up`, from Keychain (`scripts/load-slack.sh`; Slack alerts, above) | `monitoring` |
| `staging-status` | `cluster.sh create`, from Keychain (`scripts/load-staging-status-key.sh keychain`), or that script by hand from the App's `.pem` (Staging's deploy status, above) | `monitoring` (`staging-status-key`, which no pod mounts: External Secrets makes the token with it), only with `components.stagingStatus` |
| `<app>` | `new-app.py staging <app> --env-file <dotenv file>`, once its platform PR (which adds the app's store) has merged; without `--env-file`, its last line gives the `scripts/load-app-env.sh <app> <dotenv file>` to run. Either saves the keys in Keychain too; after a rebuild, `cluster.sh up` copies them back from there. Without Keychain (Linux), run `load-app-env.sh` again after every rebuild | The app's namespaces, as `<release>-env`, through the app's own store |

**Rotate a generated secret** (it leaked). Its source is immutable, so deleting it is the
only way to replace it: `cluster.sh create` makes a new one. Then pull the new value out at
once (otherwise within the hour) and restart what reads it at start.

```sh
# Grafana's admin password: delete Keychain's and the store's copy, and create makes a new
# one in both
security delete-generic-password -s easypeasyops-grafana-admin
kubectl -n secret-store delete secret grafana-admin
scripts/cluster.sh create
kubectl -n monitoring annotate externalsecret grafana-admin force-sync=$(date +%s) --overwrite
kubectl -n monitoring rollout restart deploy/grafana

# Grafana's viewer password: the same, with its names; the container beside Grafana reads
# it at start and resets the user's password
security delete-generic-password -s easypeasyops-grafana-viewer
kubectl -n secret-store delete secret grafana-viewer
scripts/cluster.sh create
kubectl -n monitoring annotate externalsecret grafana-viewer force-sync=$(date +%s) --overwrite
kubectl -n monitoring rollout restart deploy/grafana

# Argo CD's admin password: delete Keychain's (and the initial one create would adopt), and
# create makes a new one and writes its hash into argocd-secret, which logs everyone out
security delete-generic-password -s easypeasyops-argocd-admin
kubectl -n argocd delete secret argocd-initial-admin-secret --ignore-not-found
scripts/cluster.sh create

# The bucket's keys live with the bucket, not a generator: delete both copies, and
# create makes new ones and restarts the bucket with them
kubectl -n secret-store delete secret seaweedfs-s3
docker exec shortly-backups rm -rf /data/identity
docker rm -f shortly-backups
scripts/cluster.sh create
kubectl -n <app ns> annotate externalsecret <release>-db-backup force-sync=$(date +%s) --overwrite   # each app database
kubectl -n restore-drill annotate externalsecret drill-backup force-sync=$(date +%s) --overwrite
kubectl -n backups annotate externalsecret backup-copy force-sync=$(date +%s) --overwrite   # where the copy is on
```

**Replace an app's keys:** edit its dotenv file and run `scripts/load-app-env.sh` again
(every key in the file replaces what the Secret held; it prints key names, never values),
then restart the app's pods, which read their env at start.

## Expiries

`expiries.yaml` lists everything the platform depends on that expires on a date: tokens,
keys, certificates made by hand, settings, trials (PT-292). Each entry has `name`,
`expires` (a date, or `unknown` until you find it), `what`, `where` it lives, `used_by` and
`renew`. Names and dates only, never a secret's value: `tests/test_expiries.py` fails on an
entry missing a field or holding something that looks like a token.

The workflow `expiries.yml` (Mondays, and on dispatch) runs `scripts/expiries.py` and posts
one message to #platform-alerts, as the alerts bot, naming each entry past its date, due
within 30 days, or `unknown`, with its renew step. Nothing due: no post. A malformed list
fails the run.

- **Add an entry** the moment something with an expiry is made, in the PR that starts using
  it, or a PR of its own.
- **Renew one:** follow its `renew` step (a new token, then `gh secret set <name>` with it),
  then move its `expires` to the new date in a PR. The message repeats every Monday until
  that PR merges. Check it now with `uv run --script scripts/expiries.py`, or
  `gh workflow run expiries.yml`.

## Schedule watch

GitHub delays and drops scheduled runs in this repo (PT-96), and most scheduled workflows
report a red run only by GitHub's email (PT-293). `schedule-watch.yml` (daily, 08:37 in Los
Angeles, and on dispatch) runs `scripts/schedule-watch.py` over every workflow with an
`on.schedule` and posts one message to #platform-alerts, as the alerts bot, with a line per
workflow off schedule. All on time: no post. It reruns nothing, and the cloud runs' and the
nightly's own reports stay.

- **`latest scheduled run (<time>) ended failure: <url>`** (or `timed_out`,
  `startup_failure`): open the run. It repeats daily until a scheduled run of that workflow
  ends otherwise; a dispatched run doesn't clear it.
- **`no scheduled run since <time>, over <n> hours ago (cron ...)`**: no scheduled run started
  within the cron's longest gap, at least a day, plus 12 hours (a sub-daily cron gets a day:
  GitHub runs the reapers' 3-hourly crons every 8 to 24 hours). `when GitHub registered it`
  is a new workflow that never ran on schedule. Check the workflow isn't disabled
  (`gh workflow list --all`), then start it by hand (`gh workflow run <file>`) if the run
  matters now.

A skipped run (a dormant workflow whose job a repository variable skips), a cancelled one and
one still running count as on time. Check now with `uv run --script scripts/schedule-watch.py`
(it reads the runs with your `gh` login), or `gh workflow run schedule-watch.yml`.

## App CronJob and Job alerts

To the app's own channel, #<app>-alerts-<env> (Slack alerts, above), for every app's
`<app>-prod` and `<app>-staging`; the ops namespaces' stay in Alertmanager. Rules:
`deploy/argocd/platform/files/app-workloads-rules.yaml`, and `KubeJobFailed`, the platform's copy of the
stack's (`prometheus-rules.yaml`), which leaves out a restore drill's Job (PT-369:
`DatabaseRestoreDrillFailed` says that one).

| Alert | Means | First look |
| --- | --- | --- |
| `CronJobRunMissed` (ticket) | A scheduled run was never started, and its starting deadline (the service chart's: 50 minutes) has passed: the controller skipped it for good. Resolves when a run starts again. Quiet while the laptop slept 45 minutes or more in the last 3 hours (below): a CronJob still stuck fires about 2.5 hours after the wake | `kubectl -n <ns> get cronjob <name>` (LAST SCHEDULE); its events in the logs (Logs, Kubernetes events: a `FailedCreate` is a refused Job); none at all is a laptop that slept, or a long wait the controller overslept (below) |
| `CronJobLastRunFailed` (ticket) | A CronJob's latest run failed: no run of it has succeeded since that one started. Resolves when a later run succeeds, or when the failed Job is gone (the chart keeps it a day). Not sent while [a laptop sleep holds it back](#what-a-laptop-sleep-holds-back) | `kubectl -n <ns> logs job/<job_name>` while its pod is kept; after, its lines in the logs (Logs) and its events (Logs, Kubernetes events: `DeadlineExceeded` is a run longer than the job's `activeDeadlineSeconds`) |
| `KubeJobFailed` (warning) | A Job failed that no app CronJob owns: one made by hand, or a run of an ops-namespace CronJob (`monitoring/chaos-drill`, `monitoring/provenance-canary`, `monitoring/bootstrap-check`), which the inhibit rule below doesn't cover. Fires until the Job is gone. Not sent while [a laptop sleep holds it back](#what-a-laptop-sleep-holds-back) | `kubectl -n <ns> logs job/<name>`; once understood, `kubectl -n <ns> delete job <name>` clears it |

On a run of a CronJob in `<app>-prod` or `<app>-staging` `KubeJobFailed` is held back (an inhibit rule, source
`CronJobRunFailedInhibitor`, which is never sent): it would fire for the day the failed Job
is kept, later successes or not (PT-64). **A run skipped with no event at all:** the CronJob controller waits
for the next run on the VM's monotonic clock, which stops while the Docker VM is paused. A
wait of hours that the laptop half-sleeps through can end past the 50-minute deadline
(PT-99: aipostit's daily purges, 2026-11-17 and 18). Run it by hand if it matters
(`kubectl -n <ns> create job <name>-now --from=cronjob/<cronjob>`).

### What a laptop sleep holds back

A job that failed, ran late or didn't run because the laptop slept is no news: its next run
says whether anything is wrong (PT-266, PT-354). These alerts are held
back, all but the last row's in one list, Alertmanager's `inhibit_rules`
(`deploy/kind/monitoring-values.yaml`):

| Held back | For how long |
| --- | --- |
| `KubeJobNotCompleted`, `ShortlyBackupNotRunning` | While the signal is 1 |
| `ServicemonitorLatencyBudgetBurn`, the ticket only: in a dozing laptop's short wakes the node is near full CPU, and servicemonitor answers slowly (PT-386) | While the signal is 1 |
| `KubeJobFailed`, `CronJobLastRunFailed`, `DatabaseRestoreDrillFailed` | While the signal is 1; and, for a Job that failed as the laptop slept or within 25 minutes of the wake, as long as that Job is kept |
| `CronJobRunMissed`, `DatabaseBackupTooOld`, `ChaosDrillMissed`, shortly's `ShortlyCleanupNotRunning` | While the signal is 1, in their own expressions |

The signal is `platform:slept_last_3h` (`deploy/argocd/platform/files/prometheus-rules.yaml`),
1 when the laptop slept 45 minutes or more in the last 3 hours: a sleep leaves a hole in
Prometheus's scrapes of itself. So it stays 1 for up to 2h15m after a wake, and longer if the
laptop keeps dozing. A Prometheus restart or a new cluster counts as a sleep for 2h15m. The
Jobs are `platform:job_failed_in_sleep`, where a sleep of 5 minutes is enough: a Job's deadline
counts wall-clock time, so a short one can fail it. A Prometheus outage marks the Jobs that
fail then too, and one that starts with no data marks every failed Job there is. `LaptopSleptInhibitor` and
`JobFailedInSleepInhibitor` (severity `none`, never sent) carry the two to Alertmanager.

- **What it costs:** a real failure while the signal is 1 is reported once it clears: up
  to 2h15m after the wake, later if the laptop dozes again. One within 25 minutes of a wake is
  never reported for that Job, only for a later run that fails awake. That is a day away for
  `bootstrap-check` and a week for `chaos-drill`, and both start a missed run on the wake;
  servicemonitor's own CronJob problem still shows them, and `ChaosDrillMissed` says a week
  went without a chaos drill (The chaos drill). A Job run by hand has no later run:
  look at it yourself.
- **`ServicemonitorLatencyBudgetBurn` can come back after the signal clears:** the slow answers
  of the doze stay in its 6-hour window for up to 6 hours, the signal for 2h15m. Its
  dashboard (Slack alerts) then says whether it is recovering.
- **Never held back:** a page or a critical alert, and an alert about something down now.
  `ProvenanceCanaryFailing` counts as that (new pods may be refused); its next run, within 15
  minutes of the wake, clears it.
- **Is an alert held back now?** http://alertmanager.localhost:8090, Inhibited; or the two
  helper alerts in Prometheus.
- **A new alert on a job** goes on the list. An app's own rule can use the signal instead: add
  `unless on () platform:slept_last_3h == 1` to its expression.

## App scrape alerts

To the app's own channel, as the alerts above; an ops namespace's stays in Alertmanager. Rule:
the `app-scrapes` group of `deploy/argocd/platform/files/app-workloads-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `AppScrapeOverSampleLimit` (ticket) | A pod of the app has exposed more series than its limit (the service chart's `monitoring.sampleLimit`, 3000 by default) for 2 minutes. Prometheus refuses that pod's whole scrape, so the app's own alerts and SLOs are blind to it, and a canary over the limit is aborted. Other apps' scrapes are untouched (PT-379) | Prometheus's Targets page (http://prometheus.localhost:8090/targets): the pod is down with `sample limit exceeded` |

A scrape that fails for another reason (the pod down, a timeout) doesn't fire it: that is a
`TargetDown` without this alert.

**Find the series that grew.** Prometheus has none of the refused scrape, so ask the pod:

```bash
kubectl -n <ns> port-forward pod/<pod> 9100:9100 &   # the chart's metrics port
curl -s localhost:9100/metrics | grep -v '^#' | sed 's/[{ ].*//' | sort | uniq -c | sort -rn | head
curl -s localhost:9100/metrics | grep '^<metric>{' | head -50   # which label has a value per user, path or ID
```

How it grew, in Prometheus:
`scrape_samples_post_metric_relabeling{namespace="<ns>",job="<app>"}` (counted for a refused
scrape too), and `topk(10, count by (__name__) ({namespace="<ns>",job="<app>"} offset 1d))` for
a day it was still scraped.

- **A label without a bound** (a user ID, a raw path, an error's text): the app's bug. Its team
  drops the label or groups its values; rolling back to the last release stops it meanwhile.
  Raising the limit only moves the date.
- **More metrics, on purpose:** its team raises `monitoring.sampleLimit` in the app's
  `values.yaml` (service chart 1.16.0 or later). A series costs Prometheus about 10 KiB, for
  each pod that has it, and it had about 400 MiB to spare at its peak (2026-12-29): above
  about 4000, check `container_memory_working_set_bytes` against its 1536Mi limit first.

**What the limit doesn't stop:** a label whose values change at every scrape. Each scrape stays
under the limit, but the old series stay in Prometheus's memory for 2 to 3 hours
(`scrape_series_added` for the app shows it).

**The drill** (`scripts/sample-limit-drill.sh`), on kind when a PR changes it and on every
cloud run with apps: two releases of oncall-drill v0.1.0 in `oncall-drill-limit`, one with a
limit of 10. Red unless Prometheus refuses that one's scrape with `sample limit exceeded`, the
alert reaches Alertmanager for it alone, and the other's target stays up.

## External Secrets alerts

Warnings, to the platform's channel whichever app the ExternalSecret belongs to: a failed
sync breaks nothing that runs, the Secret keeps its last value. Label `exported_namespace`
is the ExternalSecret's namespace (`namespace` is the controller's). Rules:
`deploy/argocd/platform/files/external-secrets-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `ExternalSecretNotSyncing` | An ExternalSecret has been not Ready for 15 minutes: its Secret is stale, or was never made | `kubectl get externalsecret -A`; `kubectl -n <ns> describe externalsecret <name>` (the events name the store or the key it can't read; after an hour, in the logs: Logs, Kubernetes events) |
| `ExternalSecretsDown` | No controller scraped for 10 minutes: nothing is refreshed or created, and the alert above is blind | `kubectl -n external-secrets get pods`; `kubectl -n external-secrets logs deploy/external-secrets --tail=50` |

| The ExternalSecret says | Cause | Fix |
| --- | --- | --- |
| The store Secret or one of its keys doesn't exist | Never loaded, or loaded without that key | Platform secrets, above: `scripts/load-app-env.sh` for an app's, `scripts/load-slack.sh` for `alertmanager-slack` (Slack alerts), `scripts/load-staging-status-key.sh` for `staging-status` (Staging's deploy status) |
| The store isn't ready | `kubectl get clustersecretstore` shows which; `kubectl describe clustersecretstore <name>` why (its ServiceAccount or Role in `secret-store`) | `deploy/secrets/`, through a PR |
| Nothing wrong, after a fix | The next try is up to an hour away | `kubectl -n <ns> annotate externalsecret <name> force-sync=$(date +%s) --overwrite` |

**A hand-loaded secret that goes missing** (Slack's token, an app's keys: Platform secrets,
above) warns as `ExternalSecretNotSyncing` once its ExternalSecret next refreshes, so within
an hour and 15 minutes. Its Kubernetes Secret keeps the last value until then and after, so
nothing breaks at once. **When it is `monitoring/alertmanager-slack`, Slack can't carry the
alert** (a revoked token posts nothing either): it is seen only in Alertmanager
(http://alertmanager.localhost:8090) and on Prometheus's alerts page
(http://prometheus.localhost:8090/alerts). The dead man's switch (When alerting itself is
down) doesn't see it: Alertmanager still pings it. After a token change, check `kubectl -n monitoring get externalsecret alertmanager-slack`.

`ExternalSecretsDown` with the pod running is the scrape: Prometheus's Targets page
(http://prometheus.localhost:8090/targets), `external-secrets-metrics`. On a Monday
morning, `ExternalSecretsDown` firing and then resolving is the chaos drill (below).

## The chaos drill

Every Monday at 10:00 (America/Los_Angeles) the CronJob `monitoring/chaos-drill` (PT-110;
`deploy/platform/chaos-drill/`) sets off `ExternalSecretsDown` on purpose. It creates the
NetworkPolicy `external-secrets/chaos-drill`, which lets nothing in to the External Secrets
controller's pods (the controller serves only its metrics), and deletes the controller's
pod. It checks the new pod is Ready within 5 minutes, waits for the alert in Alertmanager
(the rule's 10 minutes, about 11 in all), holds the outage one more minute so Slack gets
the firing message (past Alertmanager's 30 s `group_wait`), removes the policy and checks
the alert resolves within 5 more. The controller runs throughout, unscraped; one pod restart in all. A Monday
the laptop slept through runs on wake: the drill first waits up to 2 minutes for the API
server and Alertmanager to take a connection (DNS comes back after the wake), and for the API
server to answer its first request (it can refuse one seconds after a connect, PT-346), then
touches nothing and fails if they still don't (PT-272).

**A drill missed while the cluster is down** (the laptop off or asleep over Monday 10:00;
PT-390) is made up when the cluster is back: the CronJob starts the missed run within a
minute or two of the start, whatever the day. That soon the controller is often not Ready
yet, so the drill waits, up to 15 minutes, for it to be Ready and `ExternalSecretsDown`
quiet (its log says `waiting up to 900s: ...`), then drills as usual: the Job ends Complete, about 12 minutes after the wait. Still
not settled after 15 minutes, it touches nothing and fails (`not starting: ... after 900s`):
a failed Job as any other failed run, and that week has no drill unless one is run by hand
(below). Nothing retries it before the next Monday.

**A week with no drill** is reported in #platform-alerts by one alert, `ChaosDrillMissed`,
posted again every 4 hours (Alertmanager's `repeat_interval`) until a drill completes.

| Alert | Means | First look |
| --- | --- | --- |
| `ChaosDrillMissed` (warning) | No chaos drill has completed for a week and a day: Monday's run failed, declined to start, or was deleted, and none has been made up since. `KubeJobFailed` may never have said so: it is held back for a run that failed just after a wake, and gone with the Job. Quiet while [a laptop sleep holds it back](#what-a-laptop-sleep-holds-back) (the wake starts the made-up run). Fires until a drill completes; servicemonitor shows the CronJob late for as long | `kubectl -n monitoring get cronjob chaos-drill` (LAST SCHEDULE) and `kubectl -n monitoring get jobs`; the failed Job's log if it is kept (the table below); then run the drill by hand (below): a hand run that passes resolves it |

A run that passes shows in #platform-alerts as `ExternalSecretsDown` firing, then resolved,
and the stack's `TargetDown` on `external-secrets-metrics` with it (the scrape times out).
A run that fails is a failed Job: `KubeJobFailed` (warning) in #platform-alerts
15 minutes later, for as long as the Job is kept (6 days), unless
[a laptop sleep holds it back](#what-a-laptop-sleep-holds-back).

**A policy left behind.** The drill removes the policy whenever it stops, a deleted Job or
its deadline included. Only a drill killed outright (the node, an OOM kill) leaves it:
`ExternalSecretsDown` then fires and stays (2026-11-30: 12 hours, the laptop asleep), and
`kubectl -n external-secrets get networkpolicy chaos-drill` shows it. The next drill removes
a policy older than the Job's deadline (55 minutes), which no live drill can own, waits for
the alert to resolve, then drills (PT-127). Not to wait for Monday, delete it
(`kubectl -n external-secrets delete networkpolicy chaos-drill`); nothing else holds it.

Run it by hand: one at a time, not while another change loads the cluster, and with over
2 GiB available on the node (Node metrics, below).

```sh
kubectl -n monitoring create job chaos-drill-$(date +%s) --from=cronjob/chaos-drill
kubectl -n monitoring logs -f job/<that name>      # about 12 minutes
```

To stop it early, delete the Job: the drill removes its policy on the way out. The log's
last lines are the result, in seconds from the pod's delete, for example:

```text
external-secrets Ready at 10s, ExternalSecretsDown fired at 660s, scrape restored at 660s, alert resolved at 705s (seconds from the pod's delete)
PASS
```

| The log says | Means | First look |
| --- | --- | --- |
| `not starting: ...:443 still unreachable after 120s: ...` (or `:9093`) | The cluster's DNS, the API server or Alertmanager wasn't back (or the API server still refused requests) 2 minutes into the run, mostly a laptop wake: the drill touched nothing | `kubectl -n kube-system get pods -l k8s-app=kube-dns`, `kubectl -n monitoring get pods`; once they're up, run the drill by hand (above) |
| `not starting: ... isn't Ready after 900s` or `... is still active after 900s` | The component was down, and stayed down for the 15 minutes the drill waits for it (a run made up after a cluster start waits for the controller): the drill left it alone | External Secrets alerts, above; once it is back, run the drill by hand (above) |
| `removing NetworkPolicy ..., left ...s ago by a dead drill` | A policy left behind (above), removed; the drill goes on | Why the last drill died: its Job, if still kept |
| `not starting: NetworkPolicy ... is ...s old: a drill may run` | A policy younger than the deadline: another drill, likely one started by hand | `kubectl -n monitoring get jobs`; let it finish |
| `not starting: ExternalSecretsDown didn't resolve within 300s of the removal` | The left policy is gone, but the controller is still unscraped | External Secrets alerts, above |
| `FAIL: ExternalSecretsDown didn't reach Alertmanager within 900s` | The rule, the metric it reads or the way to Alertmanager is broken: a real outage would go unseen | The rule on http://prometheus.localhost:8090/alerts; `up{job="external-secrets-metrics"}` |
| `FAIL: ... wasn't Ready within 300s` | The controller doesn't come back on its own | `kubectl -n external-secrets get pods`; their events (Logs, Kubernetes events) |
| `FAIL: ... didn't resolve within 300s` | Back, but not scraped again, or the alert stuck | Prometheus's Targets page, `external-secrets-metrics` |

Once a failure is understood, `kubectl -n monitoring delete job <name>` clears its
`KubeJobFailed`. To see the failing path without a 15-minute outage, give the alert a
deadline it can't meet (one minute of outage, then a failed Job):

```sh
kubectl -n monitoring create job chaos-drill-fail-$(date +%s) --from=cronjob/chaos-drill --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].env += [{"name": "DRILL_FIRE_WITHIN", "value": "60"}]' \
  | kubectl create -f -
```

**In the cloud runs** (PT-303) the drill runs once more, as the step *A real fault's alert
reaches the receiver* (`scripts/cloud-run.sh <provider> alert-drill`,
`scripts/lib/alert-drill.sh`), after the Watchdog's. It adds a copy of the live
`ExternalSecretsDown` rule with `for: 1m` (`external-secrets/alert-drill`, not Argo CD's: the
full 10 minutes would add about 13 to the run, this adds about 5, and EKS took 42 without it) and a route that sends the alert to the
Watchdog's receiver (`watchdog-probe`) with its resolved message, runs this Job with
`DRILL_FIRE_WITHIN=300`, and fails unless that receiver logs it firing and then resolved.
About 5 minutes. Its last line quotes both times:
`ok   alert drill: watchdog-probe's receiver got ExternalSecretsDown firing at <time>, resolved at <time>`.
Red: the drill's own `FAIL:` line (the table above), or the receiver got nothing (the route:
Alertmanager's log, as for the Watchdog step) or never the resolved message.

Next, the step *A refused Slack send's alert reaches the receiver* (PT-340;
`scripts/cloud-run.sh <provider> slack-drill`, `slack_drill` in the same file) runs the
on-call drill's `slack` fault: it posts `OncallDrillSlackRefused` to Alertmanager (JSON,
with curl through a port-forward to `kps-alertmanager`), whose
`drill-refused-slack` receiver sends it with a token Slack refuses, and fails unless
`AlertmanagerFailedToSendAlerts` for those sends reaches `watchdog-probe`. As above, a copy
of the live rule (`monitoring/kps-alertmanager.rules`) with `for: 1m` (`monitoring/slack-drill`),
and a route (`slack-drill-probe`) for `integration="slack"`, `reason="clientError"` only: a
cloud run's other failed sends (the laptop's Watchdog webhook, the Slack receivers whose
token file a run without Slack doesn't mount, `fileReadError`) don't count. Firing only (the
rule's 15-minute rate keeps it up long after). About 4 minutes. Its last line:
`ok   slack drill: Slack refused OncallDrillSlackRefused's sends, and AlertmanagerFailedToSendAlerts reached watchdog-probe's receiver at <time>`.
Red: no rule `AlertmanagerFailedToSendAlerts` in `monitoring/kps-alertmanager.rules` (the
stack's rule was turned off: `defaultRules` in `deploy/kind/monitoring-values.yaml`); Slack
sends already refused before the drill (another refusal on the cluster: Alertmanager's log);
the post refused (`... not posted to Alertmanager`: the line above it gives Alertmanager's
answer and the port-forward's errors);
or nothing at the receiver within 7 minutes (the step prints Alertmanager's Slack lines: no
`invalid_auth` means the send never reached Slack, the node's egress).

## Platform bootstrap drift

The Application `argocd/platform-bootstrap` manages itself from git (PT-352; DESIGN, The
platform chart): a merged change to `deploy/argocd/platform-bootstrap.yaml`, or to the root
chart's `fixedParameters`, reaches the cluster within a minute or two, with nothing to run
(but a field removed from that file waits for the next `up`: `cluster.sh` still owns it).
What stays the cluster's own is what `scripts/cluster.sh up` wrote: the revision, and in
`valuesObject` the architecture, the components, a profile and a create step's outputs.

Every day at 09:00 (America/Los_Angeles) the CronJob `monitoring/bootstrap-check` (PT-286;
`deploy/platform/bootstrap-check/`) compares the live Application with git's: its spec, less
the cluster's own values, every parameter `root_params` in `cluster.sh` always passes, and no
parameter it no longer passes. What git says is `expected.json` beside it, which
`scripts/gen_bootstrap_expected.py` writes (CI fails on a stale one). The check reads that one
object and changes nothing. It waits up to 5 minutes for the API server to answer, on the
monotonic clock, so a laptop sleep doesn't count. The Job's `activeDeadlineSeconds` counts
wall-clock time, sleeps included, so it is only a 12-hour backstop: at 600s, a run the laptop
slept through failed on the wake with `DeadlineExceeded`, having compared nothing (PT-374).

**The problem:** a failed run is servicemonitor's CronJob problem `bootstrap-check` in
`monitoring` (`/api/problems`) and `KubeJobFailed`, unless
[a laptop sleep holds it back](#what-a-laptop-sleep-holds-back). Its log names each
difference. The fix is a person's: the on-call agent proposes it and never runs it.

```sh
kubectl -n monitoring logs job/$(kubectl -n monitoring get jobs -l app.kubernetes.io/name=bootstrap-check \
  --sort-by=.metadata.creationTimestamp -o name | tail -1 | cut -d/ -f2)   # what differs
kubectl -n argocd get application platform-bootstrap -o jsonpath='{.status.sync.status} {.status.sync.revision}{"\n"}{range .status.conditions[*]}{.type}: {.message}{"\n"}{end}{.status.operationState.message}{"\n"}'
```

| The log says | Cause | Fix |
| --- | --- | --- |
| `spec...`, and the Application is `OutOfSync` or `Unknown` | Git's bootstrap doesn't render or the API server refuses it: the message names the field. The last good spec keeps running, and so do the root and every child | A PR with the correction, or a revert. It lands by itself |
| `spec...`, and the Application is `Synced` | A field git no longer sets that `cluster.sh` still owns from its last `up`, or a spec that no longer reads `deploy/argocd/root` or no longer syncs, so it can't take its own fix | `scripts/cluster.sh up` from an up-to-date `main` |
| `parameter <name>: missing` or `no longer passes it` | `root_params` changed what a cluster is asked for, which git can't answer for it | `scripts/cluster.sh up` |

Then check again with `kubectl -n monitoring create job bootstrap-check-$(date +%s) --from=cronjob/bootstrap-check`.

**Turn it off:** `selfManaged: false` in `deploy/argocd/root/values.yaml`, by PR. The
bootstrap stays as it is, Synced, and from then on only `cluster.sh up` changes it.

A passing run clears the CronJob problem; `KubeJobFailed` stops when the failed Job is gone
(23 hours, before the next run), or at once with `kubectl -n monitoring delete job <name>`.
While the drift stays, the problem goes for about an hour each day (the failed Job gone at
08:00, the next run at 09:00) and comes back with a new `since`. The 23 hours count from
the failure: a run that failed hours after 09:00 (the laptop slept) can keep `KubeJobFailed`
firing after the next run passed, until its Job is gone or deleted.

## cert-manager alerts

Warnings, to the platform's channel. The certificates are the two the Barman Cloud
plugin and the CloudNativePG operator talk over (`barman-cloud-client` and
`barman-cloud-server` in `cnpg-system`): 90 days, renewed 15 days before the end, so a
healthy one never has less than 15 days left; and External Secrets' webhook certificate
(`external-secrets-webhook` in `external-secrets`, one year, renewed after eight months):
without it the webhook can't start, and every ExternalSecret is refused. A renewal that fails breaks nothing until the
certificate expires; then backups stop. Label `exported_namespace` is the Certificate's
namespace (`namespace` is the controller's). Rules:
`deploy/argocd/platform/files/cert-manager-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `CertificateExpiresSoon` | A certificate has less than 7 days left: its renewal has been failing for 8 | `kubectl get certificate -A`; `kubectl -n <ns> describe certificate <name>` (the events name the CertificateRequest; after an hour, in the logs: Logs, Kubernetes events); `kubectl -n <ns> get certificaterequest` |
| `CertificateNotReady` | A Certificate has been not Ready for 15 minutes: never issued, or expired | The same; `kubectl -n <ns> get issuer` (Ready?) |
| `CertManagerDown` | No controller scraped for 10 minutes: nothing is issued or renewed, and the alerts above are blind | `kubectl -n cert-manager get pods`; `kubectl -n cert-manager logs deploy/cert-manager --tail=50` |

| The Certificate says | Cause | Fix |
| --- | --- | --- |
| Its Issuer isn't found or isn't Ready | The plugin's Issuer was refused while cert-manager's webhook wasn't serving, or was deleted | The `barman-cloud` Application makes it: `kubectl -n argocd annotate application barman-cloud argocd.argoproj.io/refresh=normal --overwrite` if its retries gave up |
| A CertificateRequest failed | `kubectl -n <ns> describe certificaterequest <name>` says why; cert-manager waits before it tries again (an hour, doubling) | Fix the cause, then wait for the next try, or `cmctl renew <name> -n <ns>` (cert-manager's CLI: `brew install cmctl`) to issue now |
| Ready again after it had expired, and backups still fail | The plugin or the operator still holds the old certificate | `kubectl -n cnpg-system rollout restart deploy/plugin-barman-cloud deploy/cloudnative-pg` |

`CertManagerDown` with the pod running is the scrape: Prometheus's Targets page
(http://prometheus.localhost:8090/targets), `cert-manager`.

The controller's restart count climbs with the laptop's sleeps (about 20 a day), by design:
its `/livez` fails once the clock has jumped more than 5 minutes in all since it started,
short sleeps added up (`clockHealth` in
`kubectl -n cert-manager logs deploy/cert-manager --previous`), so the kubelet restarts it
and its renewal timers start again from the real time. So it restarts while the laptop is
in use too, when idle sleeps of a minute or two have added up. A restart takes seconds, far
less than `CertManagerDown` waits. The liveness probe stays on: without it a renewal would come late
by as long as the laptop had slept. A restart with no `clockHealth` line in the previous
log is another kind: last state `Unknown`, exit code 255, is the node having restarted
(Docker or the cluster stopped); `OOMKilled` or `Error` is a fault.

## A pod restarting beyond wakes

`PodRestartsBeyondWakes` (ticket; to the `tickets` placeholder, and on `/api/problems`): a
container in a platform namespace restarted more than 3 over twice the node's restarts in
the last 24 hours (PT-294). Rules: `deploy/argocd/platform/files/pod-restarts-rules.yaml`.
It stays firing until the restarts leave the 24-hour window.

What a wake explains: a node restart (Docker or the laptop restarting the kind node) restarts
every container once, and one that needs the API server when it starts once more, since it
comes up before kube-apiserver. coredns counts the node's restarts. cert-manager's
controller is left out: it also restarts at sleeps that leave the node running (cert-manager
alerts, above). kube-controller-manager is left out too: `scripts/cluster.sh wake` restarts
it on purpose after every laptop wake (PT-306), most of which leave the node running, so
coredns doesn't count them (PT-318); KubePodCrashLooping still covers it failing. An app's
namespaces are left out: its own rules cover its pods.

To read one:

1. The counts: `platform:container_restarts:max{pod="<pod>"}` and
   `platform:node_restarts_24h` in Prometheus (http://prometheus.localhost:8090/graph),
   over the day. Steps at the node's restart times are wakes. Steps between them are the
   problem.
2. Why the last one ended: `kubectl -n <ns> get pod <pod> -o
   jsonpath='{.status.containerStatuses[*].lastState.terminated}'`. `Unknown`, exit 255,
   is the node restarting; `Error` seconds after start with `connection refused` to
   `10.96.0.1:443` in `kubectl -n <ns> logs <pod> --previous` is the start before the API
   server; `OOMKilled` is its memory limit; `Completed` after a `Liveness probe failed`
   event is its probe.
3. Earlier restarts: its lines and events in the logs (Logs; Kubernetes events), around
   the steps from 1.
4. Many pods' probes failing in the same minutes, with no node restart: the whole node
   stalled, often because the Mac ran out of memory (Node memory, above).

Many restarts at a node restart (deploybot on 2026-12-11: 15 restarts across 5 node
restarts in 50 minutes) is a pod that needs something slow to come back first: the fix is
in what it waits for, not in the rule. The baseline counts coredns's pods: replaced within
the day (a rollout), it undercounts and the alert can fire for ordinary wakes; with no
coredns series at all it never fires.

## Prometheus data

Prometheus keeps 30 days (`retention: 30d`, capped at 12 GB by `retentionSize`) on its own
15Gi volume, `prometheus-kps-prometheus-db-prometheus-kps-prometheus-0` in `monitoring`
(kind's local-path storage, under the node's disk), so restarts and upgrades keep it.
Settings: `deploy/kind/monitoring-values.yaml`.

- How far back it goes: `min(prometheus_tsdb_lowest_timestamp)` in Prometheus, in ms.
- How much it holds: `prometheus_tsdb_storage_blocks_bytes`. About 0.14 GB a day as the
  laptop is awake (0.24 GB if it never sleeps; 2026-12-28), so about 4 GB for 30 days; past
  12 GB the oldest blocks go first, whatever their age.
- Deleting the PVC (or the kind cluster) loses the history; Prometheus starts empty.
- **Some API server histograms have no buckets.** The API server's scrape drops the
  `_bucket` series of ten histograms no rule or dashboard reads (`kubeApiServer` in the
  values file lists them; they were a third of all series, PT-37). Their `_sum` and `_count`
  are kept, so `rate(..._sum[5m]) / rate(..._count[5m])` still gives an average; for a
  quantile, take the histogram off the list.
- **An error budget looks back only this far.** The SLO rules' 30-day window
  (`slo:sli_error:ratio_rate30d`, the SLO dashboard's "Error budget remaining") is a rate
  over the data there is: 30 days once the volume holds them (2027-01-17; it kept 10 days
  before PT-393), less after a cap or a new volume.
  An incident older than that no longer counts against the budget. The SLO dashboard
  shows how far back the data goes beside the budgets, "Budget looks back" (service chart
  1.3.1 on): `(time() - min(prometheus_tsdb_lowest_timestamp) / 1000) / 86400`, in days,
  30 at most.

## Prometheus misses rule evaluations

`PrometheusMissingRuleEvaluations` (warning, #platform-alerts) is the platform's own rule
(`deploy/argocd/platform/files/prometheus-rules.yaml`), not the stack's, which is turned off
in `deploy/kind/monitoring-values.yaml`. The stack's fires when the laptop sleeps (PT-15):
the cluster's VM is frozen, the clock jumps on wake, and every rule group counts the sleep
as missed evaluations. Ours fires only when a group misses evaluations for 15 minutes while
Prometheus is scraped without a hole, and fewer evaluations ran than its interval asks for
(a group loaded since the last wake counts a miss now and then with none skipped). So it
means a real one: alerts, the SLO ones included, are evaluated late.

- Which group, and how long it takes against its interval:
  `prometheus_rule_group_last_duration_seconds / prometheus_rule_group_interval_seconds`
  (near or above 1 is the group to look at). Shorten its queries or give it a longer interval.
- Every group at once, none of them slow: Prometheus is short of CPU. See what the node is
  busy with (`kubectl top pods -A --sort-by=cpu`); its request is under `prometheus` in the
  values file.
- Was it a sleep after all? `count_over_time(up{job="kps-prometheus"}[5m])` under 20 around
  that time is a hole in the scrapes; `pmset -g log | grep -E "Sleep|Wake"` on the Mac shows
  the sleeps.

## Traces

Where the traces path runs (`components.traces`, `cluster.sh`'s `TRACES=1`: the kind e2e and
the cloud run, never the laptop; DESIGN, Traces), an app's spans go over OTLP to the
collector (`trace-collector` in `traces`) and on to Tempo (`tempo-0`, the same namespace),
which keeps them a day. The checks prove the path once per cluster: they send a span and
find it in Tempo by its trace ID (`traces_check`, `scripts/lib/e2e-checks.sh`). Then an
app's own span (PT-181): a request to it through the front door carries a W3C `traceparent`
with a trace ID of the check's, the app continues that trace, and Tempo has the app's span
(`service.name` the app's name) under that ID. The kind e2e asks this of its app when the
app's values pass `otel.endpoint` on as `OTEL_EXPORTER_OTLP_ENDPOINT` (python-template and
shortly do; an app that sends no spans isn't asked), and sets `otel.endpoint` itself, as the
ApplicationSet does; the cloud run asks it of `shortly-staging`. Then the request's log line
(PT-192): VictoriaLogs has a line of the app's with the span's trace ID as its `trace_id`
field, the join Grafana's links make (Follow one request). An app that sends spans must log
the ID, or the check fails. The log says

```
ok   traces: trace <32 hex digits>, sent to the collector over OTLP, found in Tempo by its ID
ok   traces: a request to http://<hostname>/ (HTTP <status>), trace <32 hex digits>, found in Tempo with <app>'s span
ok   trace logs: <n> line(s) of <app> in VictoriaLogs with trace_id <32 hex digits>
```

**Find a request's trace on a run.** The cluster exists only while its job runs (a kind
e2e's runner, a cloud run until its teardown), so look then, from where `kubectl` reaches
it. The trace ID is in the app's own log line or response, for an app that sends spans
(links' shortly and app-template's python-template do), or send the request a
`traceparent: 00-<32 hex>-<16 hex>-01` header and look that trace up.

```
kubectl -n traces port-forward service/tempo 3200:3200 &
curl -s http://127.0.0.1:3200/api/v2/traces/<trace id> | jq '.trace.resourceSpans[].scopeSpans[].spans[] | {name, startTimeUnixNano, endTimeUnixNano}'
curl -s -G http://127.0.0.1:3200/api/search --data-urlencode 'q={resource.service.name="<app>"}' | jq '.traces[] | {traceID, rootTraceName, durationMs}'
```

Or in Grafana (Explore, data source **Tempo**, TraceQL as above), through the run's tools
listener. Grafana's pod is the only one Tempo's NetworkPolicy admits; a port-forward goes
through the kubelet, which no policy sees.

### Follow one request

A request's trace and its log lines share its trace ID: an app that sends spans logs it on
each line as `trace_id` (shortly and python-template do), and Grafana jumps between
them both ways (PT-192). Both links are provisioned with the data sources, so neither is
edited in the UI.

- **From a slow span to what the app logged.** Explore, data source **Tempo**, open the
  trace, then a span's **Logs for this span** button. It opens VictoriaLogs with
  `trace_id:="<trace id>"`, from a minute before the span to a minute after it (Tempo's
  `tracesToLogsV2`, `deploy/argocd/platform/templates/applications.yaml`).
- **From a log line to its trace.** Explore, data source **VictoriaLogs**, any query that
  finds the line (`request_id:="<id>"`, `level:=error`), expand it: its `trace_id` field has
  a **Trace** link that opens the trace in Tempo (the data source's `derivedFields`,
  `deploy/kind/monitoring-values.yaml`).

Without a browser, the same jump is one query each way:

```
q 'trace_id:="<trace id>"'            # VictoriaLogs (Logs, Asking it directly)
curl -s http://127.0.0.1:3200/api/v2/traces/<trace id>   # Tempo, port-forwarded as above
```

No **Logs for this span** lines: the app logs no `trace_id` (it sends spans but doesn't put
the ID on its lines), or the lines fell outside the span's time and a minute either side.
No **Trace** link on a line: it has no `trace_id` field, or the cluster has no Tempo
(the laptop: traces run only in the kind e2e and the cloud run).

**A failed trace check.**
- *The collector answered nothing, or not 200:* its pod (`kubectl -n traces get pods`,
  `logs deploy/trace-collector`). A refused span says why.
- *Not in Tempo after 60 s:* the collector's log shows an export error when Tempo refuses or
  can't be reached (its NetworkPolicy, `deploy/kind/traces-network-policies.yaml`); Tempo's
  own log (`kubectl -n traces logs tempo-0`) shows what it took in.
- *No span of `<app>` in Tempo* (or an app's spans don't arrive while the first check
  passes): the services the message lists are the ones in the trace; none means nothing
  arrived. Then the app's `OTEL_EXPORTER_OTLP_ENDPOINT` (`kubectl -n <ns> get deploy -o
  yaml`), its egress (the app's NetworkPolicy must let it reach `traces` on 4317 or 4318),
  its log's export errors (the message quotes them), and its `service.name`, which must be
  the app's name.
- *No line of `<app>` with its span's trace_id:* the message says how many of the app's lines
  carry a trace_id at all. None: the app doesn't log it (its repo's fix, as python-template's
  `app/logs.py` does it). Some: the app logged that request outside its span (an access log
  written after the span ended carries no ID), or its lines didn't reach VictoriaLogs. Ask
  the store what the app logged around then:
  `q '{kubernetes.pod_namespace="<ns>"} _time:15m | fields _time, _msg, trace_id'` (Logs,
  Asking it directly).

## Logs

Every pod's log lines are kept in VictoriaLogs (single node, `victoria-logs-0` in
`monitoring`, the platform's `logs` Application), so they outlive the pod that wrote them.
The collector (vlagent, the DaemonSet `log-collector` in the namespace of that name, the
platform's `log-collector` Application) reads each container's log file on the node and
sends the lines within seconds. Read them in Grafana, or ask VictoriaLogs directly (both
below).

**What a line looks like there.** It is indexed by where it came from, its stream:
`kubernetes.pod_namespace`, `kubernetes.pod_name`, `kubernetes.container_name`. A JSON line
(aipostit's) is taken apart: `msg` becomes `_msg`, `ts` becomes `_time`, and every other
key (`request_id`, `route`, `status`, `level`...) is a field to search by. Any other line is
kept whole as `_msg`. Never make a per-request value a stream field
(`deploy/kind/log-collector-values.yaml`).

**In Grafana.** http://grafana.localhost:8090, Explore, data source **VictoriaLogs**. The
query language is LogsQL (not Loki's LogQL): a stream filter in braces, then fields, then
pipes.

```
{kubernetes.pod_namespace="aipostit-prod"} request_id:="<id>"
{kubernetes.pod_namespace="aipostit-prod"} level:=error
_time:1h | stats by (kubernetes.pod_namespace) count() lines
```

Without typing a query: the **Logs** dashboard (http://grafana.localhost:8090/d/logs,
`files/logs-dashboard.json` in `deploy/argocd/platform`). Type a namespace into
**Namespace** (`shortly-prod`, or a regular expression such as `shortly-.*`; `.*` is every
namespace), or open it for one with `?var-namespace=shortly-prod`. It shows the lines per
level over time, the error lines counted per namespace, container and message, and those
lines in full. A level is counted as the app spelled it (`ERROR` and `error` are two series), and the
lines that carry no level are a series with no name.

The data source is provisioned (`grafana.additionalDataSources`,
`deploy/kind/monitoring-values.yaml`), so it can't be edited in the UI. Is it healthy:
Connections, Data sources, VictoriaLogs, **Test**. If Test fails, the store is down or its
NetworkPolicy no longer admits Grafana's pods.

Its plugin, `victoriametrics-logs-datasource`, is kept on a volume of its own
(`grafana-plugins` in `monitoring`, mounted at Grafana's plugin directory), so Grafana
starts with it whether the laptop is online or not. Grafana downloads it from grafana.com
only when the volume doesn't hold the pinned version: on a new cluster, after the PVC was
deleted, and after a bump of `grafana.plugins`. Offline, that one start waits for the
network (`kubectl -n monitoring logs deploy/grafana -c grafana | grep -i plugin`).
Because one node attaches that volume at a time, a Grafana rollout stops the old pod before
it starts the new one (a rolling update with `maxSurge: 0`): Grafana is away for its start time.

**Asking it directly.** `kubectl -n monitoring port-forward svc/victoria-logs 9428`, then its own UI
at http://localhost:9428/select/vmui, or:

```sh
q() { curl -s localhost:9428/select/logsql/query --data-urlencode "query=$1"; }
# Lines per namespace over the last hour: is everything arriving?
q '_time:1h | stats by (kubernetes.pod_namespace) count() lines'
# Everything one aipostit request logged (its X-Request-ID)
q '{kubernetes.pod_namespace="aipostit-prod"} request_id:="<id>"'
# The same request at the front door too: no stream filter
q 'request_id:="<id>"'
```

The front door's proxy logs every request it answers, the ones that never reached an app
included: [The access log](#the-access-log).

**The store.** It keeps 30 days (`retentionPeriod: 30d`), or less if the logs outgrow 800 MiB
first (`retentionDiskSpaceUsage`: the oldest day goes, whatever its age), on its own 1Gi
volume, `server-volume-victoria-logs-0` in `monitoring` (kind's local-path storage, under
the node's disk), so restarts and upgrades keep it. Settings:
`deploy/kind/victoria-logs-values.yaml`. It listens on `victoria-logs.monitoring.svc:9428`
and has no login of its own, so a NetworkPolicy lets only the collector's namespace,
Grafana and Prometheus connect: don't give it a route on the Gateway.

- Is it up: the `logs` Application is Synced and Healthy, and in Prometheus
  `up{job="victoria-logs"}` is 1.
- How much it holds: `sum(vl_data_size_bytes)` in Prometheus.
- Deleting the PVC (or the kind cluster) loses the logs; VictoriaLogs starts empty.

**The collector.** `log-collector` is one of the two namespaces at Pod Security `privileged`
(the other is `node-exporter`, Node metrics below),
because reading the node's files takes a hostPath volume; nothing else belongs in it. The
pod runs as root (the kubelet's log files are root's alone) with no capabilities, the
node's `/var/log` read-only, and one directory it may write: the node's
`/var/lib/vl-collector`, where it notes how far it has read each file and buffers lines
(up to 1 GiB) while VictoriaLogs is away, so that replacing either pod neither skips nor
re-sends lines. Settings: `deploy/kind/log-collector-values.yaml`.

- Is it sending: `rate(vl_rows_ingested_total[5m])` in Prometheus is above 0 (Argo CD alone
  logs every few seconds), and the per-namespace count above lists every namespace.
- Nothing arrives: `kubectl -n log-collector get pods` and `logs ds/log-collector` (a refused
  connection is the store down or its NetworkPolicy; "permission denied" is the security
  context).
- A pod deleted before its lines were read loses them: the kubelet removes its files with it.
  Recreating the kind node loses the reading positions with the rest of its disk.

### Kubernetes events

The API server forgets an event an hour after it last happened. `event-exporter` (one pod
in the namespace of that name, the platform's `event-exporter` Application,
`deploy/kind/event-exporter.yaml`) writes every event, from every namespace, as a JSON line
to its stdout, so they are kept with the logs, 30 days. Fields: `reason`, `type` (`Normal`
or `Warning`), `involvedObject.kind`, `involvedObject.namespace`, `involvedObject.name`,
`reportingController`; the event's message is `_msg`, its time `_time`.

```
# What happened to this pod (or Deployment, ExternalSecret, Certificate...: its kind and name)
_time:1d {kubernetes.pod_namespace="event-exporter"} involvedObject.namespace:=aipostit-prod involvedObject.kind:=Pod involvedObject.name:=<pod>
# Every Warning in this namespace since yesterday
_time:1d {kubernetes.pod_namespace="event-exporter"} involvedObject.namespace:=aipostit-prod type:=Warning
# Which warnings, where, how often (BackOff, Unhealthy, FailedScheduling, Failed, FailedCreate, Evicted...)
_time:1d {kubernetes.pod_namespace="event-exporter"} type:=Warning | stats by (involvedObject.namespace, reason) count() events | sort by (events desc)
# How much it writes a day
_time:1d {kubernetes.pod_namespace="event-exporter"} | stats count() events, sum_len(_msg) bytes
```

- An event is written when it first happens: its repeats (the count `kubectl get events`
  shows) are not written again, so a crash loop is one `BackOff`, not hundreds.
- It may list and watch events, nothing else. Its own log lines (warnings and errors only)
  are on stderr: `kubectl -n event-exporter logs deploy/event-exporter`.
- While it is down, events still reach the API, and a restart writes those of the last
  minute again: a longer outage leaves a gap in the logs, not in `kubectl get events`.
  Its pod's alerts (`KubePodCrashLooping`...) go to #platform-alerts.

### Log alerts

Nothing fails when logs stop arriving, so rules watch the pipeline's own metrics
(`deploy/argocd/platform/files/logs-rules.yaml`, the PrometheusRule `log-pipeline` in
`argocd`, beside Argo CD's). Warnings, except the buffer: what it drops is gone. They carry
the namespace of the part they are about, `log-collector` or `monitoring`, which is what
routes them to #platform-alerts (Slack alerts, above).

| Alert | Means | First look |
| --- | --- | --- |
| `LogsNotArriving` | VictoriaLogs took in no line for 15 minutes, or isn't scraped. Nothing is lost yet: the collector buffers | `kubectl -n monitoring get pods victoria-logs-0`; `up{job="victoria-logs"}` in Prometheus; then the collector, as below |
| `LogCollectorNotSending` | A collector's sends have failed for 10 minutes (a restart of the store is a few minutes of this) | `kubectl -n log-collector logs <pod> --tail=50`: a refused connection is the store down or its NetworkPolicy |
| `LogCollectorBufferNearlyFull` (critical) | Over 80% of the 1 GiB buffer (`maxDiskUsagePerURL`) is unsent lines: at the cap the oldest are dropped | Why it isn't sending (the two above); how full: `vlagent_remotewrite_pending_data_bytes`; dropped already: `vlagent_remotewrite_packets_dropped_total` |
| `LogCollectorPodMissing` | A node has had no ready collector pod for 15 minutes: its pods' logs aren't read, and a pod deleted meanwhile takes its lines with it | `kubectl -n log-collector get pods -o wide`; `kubectl -n log-collector describe ds log-collector` ("permission denied" in the pod's logs is the security context) |
| `LogStoreNearItsSizeCap` | The store holds over 80% of `retentionDiskSpaceUsage` (800 MiB) for 30 minutes. The volume won't fill: at the cap the oldest day goes, so the logs go back less than 30 days | Who writes the most: `_time:1d \| stats by (kubernetes.pod_namespace) sum_len(_msg) bytes \| sort by (bytes desc)`. Then quieten that app, or raise the cap and the volume together (`deploy/kind/victoria-logs-values.yaml`) |

## Node metrics

node-exporter (the DaemonSet `node-exporter` in the namespace of that name, the platform's
`node-exporter` Application) reports the kind node's CPU, memory and disk to Prometheus as
`node_*`, job `node-exporter`. The node's disk is the one everything is kept on:
Prometheus's volume, the logs' volume and the backup bucket are directories under the
node's `/var` (`node_filesystem_avail_bytes{mountpoint="/var"}`), which is the Docker VM's
disk.

`node-exporter` is the other namespace at Pod Security `privileged`: it reads the node's
`/proc`, `/sys` and `/` through hostPath volumes, all read-only, and nothing else belongs
in it. The pod is not root, has no capabilities, no token for the API and no host network,
so its NetworkPolicy holds: only Prometheus may connect, and it may connect to nothing.
Because it is on the pod network, `node_network_*` describes the pod's own interface, not
the node's. Settings: `deploy/kind/node-exporter-values.yaml`.

- Is it up: the `node-exporter` Application is Synced and Healthy, and in Prometheus
  `up{job="node-exporter"}` is 1.
- The target is down with `context deadline exceeded`: its NetworkPolicy no longer admits
  Prometheus's pods (Network policies, above). `kubectl -n node-exporter get pods` shows a
  pod refused at admission as a DaemonSet with none (`describe ds/node-exporter`).

The stack's node rules and dashboards read these (`defaultRules.rules.node*` and
`nodeExporter.forceDeployDashboards`, `deploy/kind/monitoring-values.yaml`): in Grafana,
**Node Exporter / Nodes** and the two **USE Method** dashboards. Their warning and critical
alerts (`Node...`) go to #platform-alerts.

### The node's disk is filling up

`NodeFilesystemSpaceFillingUp` (under 15% free and, at the last 6 hours' pace, none left
within a day: warning; under 10% and 4 hours: critical) and `NodeFilesystemAlmostOutOfSpace`
(under 5% free: warning; under 3%: critical). It names `mountpoint="/var"`, once: the disk
everything shares (the files Docker binds into the node from it, `/etc/hostname`, `/etc/hosts`
and `/etc/resolv.conf`, aren't reported). Act on the warning: the kubelet starts evicting
pods, prod's too, when the disk it keeps images and pods on is nearly full, and Postgres
stops when it can't write.

```sh
# Free space on the node's disk, as a share of it
#   node_filesystem_avail_bytes{mountpoint="/var"} / node_filesystem_size_bytes{mountpoint="/var"}
# What the volumes hold, biggest first (Prometheus, the logs, the bucket, the databases)
#   sort_desc(kubelet_volume_stats_used_bytes)
# The rest, on the node: images and containers, the pods' log files, the volumes' directories
docker exec shortly-control-plane du -xsh /var/lib/containerd /var/log /var/local-path-provisioner
# The same disk holds everything else Docker has on the laptop
docker system df
```

- **A volume grew.** Prometheus and VictoriaLogs cap themselves (`retentionSize`,
  `retentionDiskSpaceUsage`: Prometheus data and Logs, above): lower the cap in a PR. The
  bucket and the databases don't: The backup bucket, below, and the app's runbook.
- **Images.** Every release leaves its image on the node. Propose
  `docker exec shortly-control-plane crictl rmi --prune` (removes the images no container
  uses; a rollback to one pulls it again).
- **Something else of Docker's** (`docker system df`: other images, build cache, volumes):
  that is Emrah's to prune, or the VM's disk to grow (Docker Desktop, Settings, Resources).
- A `tmpfs` mount point (`/run`, `/tmp`) is the node's memory, not its disk: look at what
  writes there instead.

## The backup bucket

Where the apps' databases keep their backups: SeaweedFS serving S3 from the container
`shortly-backups` beside the kind node, with its data and its S3 keys on the Docker volume
`shortly-backups` (`scripts/lib/bucket.sh`; PT-45). `cluster.sh create` starts it and copies
its keys into the store; pods reach it as `seaweedfs.backups.svc`, an ExternalName Service
(the platform's `backups` Application, `deploy/kind/backups.yaml`). `cluster.sh down`
removes the container and keeps the volume, so the next `up` serves every backup again and
brings each database back from its own (A rebuilt cluster's databases, below);
`cluster.sh down --purge-backups` deletes them. An app's database (the service chart's
`database.cluster`, a CloudNativePG Cluster) archives WAL continuously and takes base
backups there, to `s3://cnpg-backups/<ns>/<release>-db`, through the Barman Cloud plugin.
Whether an app's backups run is in the app's runbook; restoring one is Restore an app
database, below.

Its S3 keys are its only guard: no NetworkPolicy reaches a container outside the cluster, so
any pod can connect to it, but a request without the keys gets 403 (DESIGN, Known
limitations; links' kind e2e checks that 403, PT-187). Keep the keys to the store and the
databases' `<release>-db-backup` Secrets.

Retention (`database.cluster.backup.retention`) is applied by the plugin's sidecar in the
Cluster's own pods. A folder whose Cluster is gone is never expired: a removed app's
backups stay until someone deletes them (Remove an app's backups, below).

```sh
docker ps --filter name=shortly-backups                       # Up: the bucket runs
docker volume inspect shortly-backups -f '{{.CreatedAt}}'      # when its backups began
kubectl -n backups get service seaweedfs                       # ExternalName shortly-backups
kubectl -n cnpg-system get pods                                # the operator and the plugin
```

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| A database's archiving fails with errors on access or credentials | Its `<release>-db-backup` ExternalSecret isn't Ready, or the bucket's keys were rotated and it still holds the old ones | `kubectl -n <ns> describe externalsecret <release>-db-backup`; after a rotation, the force-sync in Platform secrets |
| Errors connecting to `seaweedfs.backups.svc` | The bucket's container is down, or wasn't started (a cluster brought up without `create`) | `docker ps -a --filter name=shortly-backups`, `docker logs shortly-backups`; `scripts/cluster.sh create` starts it |
| `create` fails: "secret-store/seaweedfs-s3 holds other keys than the bucket's" | The store's keys aren't the bucket's (one was replaced by hand) | Keep the bucket's: `kubectl -n secret-store delete secret seaweedfs-s3`, `scripts/cluster.sh create`, then the force-syncs in Platform secrets |
| No new backups at all, on the laptop | The Mac slept, or the operator isn't running | `kubectl -n cnpg-system get pods`; a ScheduledBackup catches up at its next run |
| Archiving fails with "WAL archive not empty" after a Cluster was recreated | A new Cluster won't archive into a folder that holds another one's WAL: the database was lost (or deleted) and Argo CD recreated `<release>-db` empty | Restore what you need from the old folder first (Restore an app database), then move it aside: A lost database, below |

Deleting the volume (`down --purge-backups`, or Docker's own prune) loses every backup;
on a real cluster this is a bucket in another account, with versioning and object lock.
Before PT-45 the bucket ran in the cluster: what it held stays on the old cluster's PVC
`backups/data-seaweedfs-0` until that cluster is deleted, and isn't served.

The bucket's folders, from its own shell (read only):

```sh
docker exec shortly-backups sh -c 'echo "fs.ls -l /buckets/cnpg-backups" | weed shell'
docker exec shortly-backups sh -c 'echo "fs.du /buckets/cnpg-backups/<ns>" | weed shell'
```

**A rebuilt cluster's databases.** `cluster.sh up` does this by itself
(`bucket_restore_databases` in `scripts/lib/bucket.sh`, PT-186). It runs for each app
database that the cluster doesn't have yet and whose folder `cnpg-backups/<ns>/<release>-db`
holds a base backup:
1. It moves that folder aside to `cnpg-backups/<ns>-rebuilt-<yyyymmddHHMM>/<release>-db`.
2. It creates the namespace, the keys and the ObjectStore as the app's render has them
   (`scripts/check-apps.py`).
3. It creates the Cluster, bootstrapped by `recovery` from the moved folder: every row, up to
   the last archived WAL.

`up` waits for each Cluster to be healthy, then sets its bootstrap back to the chart's
(`initdb`) and deletes the `<release>-db-rebuilt` ObjectStore. The operator reads a
bootstrap only when it creates a Cluster, so this changes nothing in the database. Argo CD
needs it: its server-side diff would send both bootstraps to the operator's webhook, which
refuses them, and the app would never sync (2026-12-10). The app's Application then adopts
the Cluster as the chart renders it. The Cluster archives into its own, now empty, folder.
`up` prints `databases: <ns>/<release>-db restored; Argo CD adopts it` for each.

A database with no backup (a fresh bucket, a new app) starts empty with initdb, as before.
"No backup" means the bucket's listing answered and has no folder for it. When `up` can't
tell (an `fs.ls` that came back empty, a folder with WAL but no base backup) it stops with
`FAIL: couldn't tell whether cnpg-backups/<ns>/<release>-db holds a base backup`, before any
app syncs: list the folder as the message says, then run `up` again. On 2026-12-10 such a
listing was read as "no backup" and prod started empty (PT-186; recovered as A lost
database, below). A Cluster that already exists is never touched, so an `up` on a running cluster changes no
database. An `up` that dies after moving a folder aside but before restoring it (a second
`down` while it runs; 2026-12-11) leaves `cnpg-backups/<ns>` empty and the backups in the
moved folder. The next `up` finds them there, the newest `<ns>-rebuilt-<stamp>/<release>-db`
with a base backup, and restores from it without moving anything: `databases: <ns>/<release>-db's
backups are in cnpg-backups/<ns>-rebuilt-<stamp>/<release>-db, where an interrupted up moved
them` (PT-205). It only does so while the folder is empty; one with WAL in it still stops
`up`. The moved folder stays until you delete it, like a lost database's below, once the
restored database has a base backup of its own (`kubectl -n <ns> get backups.postgresql.cnpg.io`).

```sh
kubectl -n <ns> get cluster <release>-db -o jsonpath='{.spec.bootstrap}{"\n"}{.status.phase}{"\n"}'
kubectl -n <ns> get cluster <release>-db -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}'
```

If the recovery fails (the Cluster never becomes healthy; its `<release>-db-1-full-recovery`
Job's log says why), the backups are untouched in the moved folder. Delete the Cluster and
restore from that folder with `scripts/restore-db.sh <app> <env> --from
s3://cnpg-backups/<ns>-rebuilt-<yyyymmddHHMM>` (Restore an app database).

If `up` stopped after a restore but before handing the Cluster back, its app's Application
stays `Unknown`. Its condition says `ComparisonError ... spec.bootstrap: Forbidden: Only one
bootstrap method can be specified at a time`, and none of the app's workloads deploy. Once
the Cluster is healthy, propose the step `up` would have taken, with the app's database and
owner from its `recovery`:

```sh
kubectl -n <ns> patch cluster <release>-db --type=json -p '[{"op":"replace","path":"/spec/bootstrap","value":{"initdb":{"database":"<db>","owner":"<db>"}}},{"op":"remove","path":"/spec/externalClusters"}]'
```

**A lost database.** This is a Cluster lost or deleted on a running cluster, which Argo CD
recreates empty. `up` doesn't do this one for you. The recreated, empty Cluster can't archive until its folder is free:
it is Ready, but its condition `ContinuousArchiving` is False ("unexpected failure invoking
barman-cloud-wal-archive"; the sidecar's log says `barman-cloud-check-wal-archive` failed).
Once anything worth keeping is restored from the old backups (it can also be done after
the move, with `--from`), propose moving them aside, under a name that says when. Name the
`<release>-db` folder inside it: a restore reads `<folder>/<release>-db/`, and `fs.mv` to a
folder that doesn't exist yet renames the folder itself instead of moving it into one.

```sh
docker exec shortly-backups sh -c \
  'echo "fs.mv /buckets/cnpg-backups/<ns>/<release>-db /buckets/cnpg-backups/<ns>-lost-<yyyymmdd>/<release>-db" | weed shell'
docker exec shortly-backups sh -c 'echo "fs.ls /buckets/cnpg-backups/<ns>-lost-<yyyymmdd>/<release>-db" | weed shell'   # base, wals
kubectl -n <ns> get cluster <release>-db -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")]}'
```

Archiving resumes by itself, with no restart: Postgres retries the failed WAL file within
a minute, and the free folder lets it through (PT-105, 2026-11-19: `ContinuousArchiving`
True 19 s after the move). Then restore from the moved folder with
`scripts/restore-db.sh <app> <env> --from s3://cnpg-backups/<ns>-lost-<yyyymmdd>` (Restore
an app database); on PT-105's scratch Cluster it brought back the rows from before the
base backup and the ones only in WAL after it. Nothing expires the moved backups: delete
the folder when they aren't needed (below).

**Remove an app's backups.** Removing an app (Confluence, Remove an app) deletes its
backups by hand, after its namespaces are gone and after an export if one is wanted
(`scripts/restore-db.sh <app> <env> --keep`, then `pg_dump` from the copy). Propose, per
environment:

```sh
docker exec shortly-backups sh -c 'echo "fs.rm -r /buckets/cnpg-backups/<app>-<env>" | weed shell'
```

It can't be undone. Check with the `fs.ls` above that the folder is gone and the others are
still there.

## A database turned off: what stays

Argo CD never prunes or deletes the database the service chart's `templates/database.yaml`
renders, nor what keeps it archiving and reachable (PT-326). With `database.cluster.enabled:
false`, or the Application deleted, these stay: the Cluster `<release>-db` and its PVCs, the
ObjectStore (WAL keeps archiving to the bucket), the NetworkPolicy (the app's pods still reach
it), the PodMonitor, and with bucket keys the ExternalSecret `<release>-db-backup` and its
Secret. The ScheduledBackup differs: it stays when the Application is deleted (base backups go
on), but turning the database off prunes it, so new base backups stop there. The same goes for
one of the others alone when its switch goes off (`credentials` off `keys`,
`networkPolicy.enabled`, `monitoring.enabled`; `backup.enabled` keeps the ObjectStore and
prunes the ScheduledBackup). The Application shows OutOfSync (those objects "require pruning")
and `ArgoCDAppOutOfSync` fires until they're gone.

To remove them, propose it and wait for Emrah's yes. Deleting the Cluster deletes its PVCs, so
its data: if it may be needed, restore a copy first (below). The ScheduledBackup, where it is
left, goes first, so no backup starts against a Cluster being deleted; its Backup objects go
with it, while the backups in the bucket stay (The backup bucket, above):

```sh
kubectl -n <app>-<env> delete scheduledbackup/<release>-db --ignore-not-found
kubectl -n <app>-<env> delete cluster/<release>-db objectstore.barmancloud.cnpg.io/<release>-db \
  externalsecret/<release>-db-backup networkpolicy/<release>-db podmonitor/<release>-db --ignore-not-found
```

## The backup copy

A second copy of the backups, off the laptop: the GCS bucket `<project_id>-backup-copy`
(`infra/gcp/foundation/backup-copy.tf`, PT-350), private and encrypted by Google at rest. It
holds prod's data. Two service accounts reach its objects: `backup-copy-writer` adds and lists
them, and can't read, overwrite or delete one; `backup-copy-reader` reads them. CI sees the
bucket's settings and its objects' names, never their content.

Every hour, at :43, the CronJob `backups/backup-copy` (`deploy/backup-copy/copy.yaml`) copies
what the local bucket holds and the copy doesn't yet, each database under the same
`<ns>/<release>-db`. Folders moved aside (`<ns>-rebuilt-...`, `<ns>-lost-...`) are left out:
they were copied under their first name, but for what was archived between the last run and the
move. It runs only where the store has its keys
(`components.backupCopy`); until then the backups are on the laptop only.

**Turn it on** (the owner, once, after the foundation is applied: The GCP foundation):

```sh
gcloud auth login                            # if it has expired; the project is <project_id>
scripts/load-backup-copy.sh                  # makes both keys, into Keychain; prints no value
scripts/cluster.sh up                        # copies them into the store, turns the copy on
kubectl -n backups create job --from=cronjob/backup-copy backup-copy-manual   # or wait for :43
kubectl -n backups logs -f job/backup-copy-manual                             # "Copied (new)", no ERROR
gcloud storage ls "gs://<project_id>-backup-copy/*/*/base/"                   # each database's backups
```

Then run it a second time, under another Job name: it must pass and copy only what is new since.
`immutable file modified` right after a first copy means the two buckets' checksums don't
agree, not a database that started over: stop, and don't move anything aside.

The keys don't expire. A rebuilt cluster gets them from Keychain. `up` turns the copy off
where the store has no keys, and its alert with it.

**`BackupCopyStale`**: no run has passed for 6 hours, and the laptop hasn't just slept. A
finished run's Job is gone after 10 minutes; its log stays. In Explore, the last day's:
`_time:1d {kubernetes.pod_namespace="backups", kubernetes.container_name="copy"} ERROR`

| Its log says | Cause | Fix |
| --- | --- | --- |
| `immutable file modified` | A database started over, empty, in the folder of one already copied: its new files have the old ones' names, and the writer can't overwrite. No later backup is copied until this is fixed | Restore what is needed from the old copy first. Then the owner moves it aside: `gcloud storage mv gs://<project_id>-backup-copy/<ns>/<release>-db gs://<project_id>-backup-copy/<ns>-lost-<yyyymmdd>/<release>-db` |
| `invalid_grant`, `401` | The writer's key was deleted in GCP | `scripts/load-backup-copy.sh`, `scripts/cluster.sh up`, then the force-sync below (else up to an hour) |
| `403` on `storage.googleapis.com` | The bucket's policy, or the foundation isn't applied | `terraform plan` in `infra/gcp/foundation` |
| Errors on `seaweedfs.backups.svc` | The local bucket | The backup bucket, above |
| No log at all | No Job started, or its Secret is missing | `kubectl -n backups get cronjob,events,externalsecret` |

**A key leaked.** Delete it in GCP, and make new ones:

```sh
gcloud iam service-accounts keys list --managed-by=user \
  --iam-account backup-copy-<writer|reader>@<project_id>.iam.gserviceaccount.com
gcloud iam service-accounts keys delete <key id> \
  --iam-account backup-copy-<writer|reader>@<project_id>.iam.gserviceaccount.com
scripts/load-backup-copy.sh && scripts/cluster.sh up      # then delete the other account's old key too
kubectl -n backups annotate externalsecret backup-copy force-sync=$(date +%s) --overwrite
kubectl -n restore-drill annotate externalsecret backup-copy force-sync=$(date +%s) --overwrite
```

The reader's key read every database's backups, prod's included. The writer's could read
nothing, but may have added files, such as a false newer backup: compare the copy's
`base/` folders with the local bucket's, and until they agree restore only to a time before
the leak (`--target-time`).

A copy is deleted 90 days after it was made, whether or not newer ones arrive: once the
laptop is lost, that is how long there is to restore from it. To keep the copies longer,
propose removing the rule (it is back at the next apply of the foundation):
`gcloud storage buckets update gs://<project_id>-backup-copy --clear-lifecycle`. A deleted
object can be brought back for 7 days: `gcloud storage restore`. A removed app's copies go the
same way, by age; to delete them at once, the owner runs
`gcloud storage rm --recursive gs://<project_id>-backup-copy/<app>-<env>`.

Its cost is in the billing export under the label `purpose: backup-copy`, a day late:

```sql
SELECT invoice.month, ROUND(SUM(cost), 4) AS cost
FROM `<project_id>.billing_export.gcp_billing_export_resource_v1_*`, UNNEST(labels) AS l
WHERE l.key = 'purpose' AND l.value = 'backup-copy'
GROUP BY 1 ORDER BY 1
```

**Restore onto a new laptop.** The laptop, or its disk, is gone. The copy holds everything up
to its last run. It expires by age, so do this within 90 days of that run: nothing renews it
once the laptop is gone. On the new laptop, as the owner, from a checkout of this repo with
the tools (`scripts/install-prereqs.sh`, and `gcloud` and `jq`, which it doesn't install) and
Docker Desktop running. If the laptop was stolen, first delete its two keys in GCP (the list
and delete commands in A key leaked, above): nothing here needs them.

```sh
gcloud auth login && gcloud config set project <project_id>
gcloud storage ls -l "gs://<project_id>-backup-copy/*/*/base/*/backup.info"   # the newest per database
scripts/cluster.sh create                    # the cluster and an empty backup bucket
scripts/fetch-backup-copy.sh                 # copies the copy into it, with your login
```

Then load what else was in the lost laptop's Keychain: the apps' keys
(`scripts/load-app-env.sh`, Platform secrets) and the Slack bot token
(`scripts/load-slack.sh`; without it `up` fails at its end, after the restore). And:

```sh
scripts/load-backup-copy.sh                  # new keys for the copy
scripts/cluster.sh up                        # restores each database, as after a rebuild
kubectl get clusters.postgresql.cnpg.io -A   # each "Cluster in healthy state"
kubectl -n shortly-prod exec shortly-db-1 -c postgres -- psql -d shortly -tAc 'SELECT count(*) FROM links'
```

Then delete the lost laptop's keys if you haven't: the older of each account's two
(`CREATED_AT` in the list). A fetch that was cut
short: `scripts/fetch-backup-copy.sh --resume`, before `up`. If `up` says a database "has no
backup", that "only the apps that rendered are restored" or that one was "skipped", that
database starts empty and its backups stay in the bucket: The backup bucket, A lost database. This hasn't
been run on a second laptop; the daily drill from the copy (Restore drills) proves the copy
restores, and `scripts/rebuild-drill.sh` the `up` half.

## Restore an app database

`scripts/restore-db.sh <app> <env>` restores the service chart's database `<app>-db` in
`<app>-<env>` from its backups into a new Cluster, `<app>-db-restore` in namespace
`restore-drill`: the newest base backup and every archived WAL segment after it, so any
moment of the retention window. It never touches the source, and the copy archives nowhere.
It checks the copy is healthy and, restoring to the latest moment, has the source's tables,
and prints how long it took.

The copy is one more Postgres on the node. On the laptop, first check the node has memory
to spare and nothing else is loading it (an e2e run, a Docker test suite): with under 2 GiB
available, the node can thrash and take the control plane down with it (PT-102's first
drill, 2026-11-18).

```sh
docker exec shortly-control-plane free -m        # "available" over 2048
```

```sh
scripts/restore-db.sh <app> <env> --keep                                   # the latest
scripts/restore-db.sh <app> <env> --keep --target-time "2026-11-18 21:30:00-08"   # as it was then
scripts/restore-db.sh <app> <env> --check-sql "SELECT count(*) FROM <table>"      # print a check
scripts/restore-db.sh <app> <env> --keep --from s3://cnpg-backups/<app>-<env>-lost-<yyyymmdd>   # a lost database's
kubectl -n restore-drill exec -it <app>-db-restore-1 -c postgres -- psql -d <app>
```

`--from` restores from a folder moved aside after the database was lost (The backup
bucket, A lost database) instead of the live ObjectStore's: the folder that holds
`<app>-db/`. The tables aren't compared with the source's, which is the recreated, empty
Cluster.

Without `--keep` the copy is deleted when the script ends (a drill). To put the restored
data back into the app's database, replacing its content (a logical copy: the Cluster, its
backups and the app's credentials stay as they are), propose:

```sh
kubectl -n restore-drill exec <app>-db-restore-1 -c postgres -- pg_dump -d <app> --format=custom --no-owner --no-privileges >/tmp/restore.dump
kubectl -n <app>-<env> exec -i "$(kubectl -n <app>-<env> get cluster <app>-db -o jsonpath='{.status.currentPrimary}')" -c postgres -- \
  pg_restore -d <app> --clean --if-exists --no-owner --role=<app> --exit-on-error </tmp/restore.dump
kubectl -n restore-drill delete cluster/<app>-db-restore objectstore/<app>-db-restore-source secret/<app>-db-restore-backup
rm /tmp/restore.dump
```

Writes made since the target time are replaced: say so in the incident. The app's own
runbook may add checks of its data (shortly's restore drill in links).

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `no ObjectStore <app>-db` | The app's backups are off (`database.cluster.backup.enabled`) | Nothing to restore from |
| The copy never becomes healthy; its logs say no backup was found | No base backup yet, or none before `--target-time` | `kubectl -n <app>-<env> get backups.postgresql.cnpg.io`; a target inside the retention window and after the first base backup |
| Errors connecting to `seaweedfs.backups.svc` | The bucket's container is down | The backup bucket, above |

## Restore drills

Every day at 16:00 (America/Los_Angeles), when the laptop is usually awake, each database
with backups is restored into a scratch copy and checked (PT-44). The CronJob
`restore-drill/drill-<namespace>` runs `scripts/restore-db.sh --drill <namespace>/<cluster>`:
a Cluster `drill-<namespace>` in
`restore-drill`, bootstrapped from the database's latest base backup and WAL, healthy within
5 minutes, then deleted. Kyverno makes one CronJob per ScheduledBackup
(`deploy/policies/restore-drill.yaml`), so a new app's database gets its drill with no edit
here and a removed one loses it. The drill runs as `restore-drill/restore-drill`: it only
reads the source's Cluster and ObjectStore, and restores with the bucket keys in Secret
`drill-backup` (`deploy/restore-drill/drill-backup.yaml`), or, from a bucket reached by
workload identity (a GKE run's), as the copy's own service account, with no keys. Each GKE
run runs dbcanary's drill once (The weekly GKE run). A drill missed while the laptop slept starts on
waking, up to 6 hours late, and one the laptop slept through mid-run finishes after waking
(the Job's deadline is 6 hours too, and a copy whose removal timed out goes at the next run:
PT-250). From 16:00 the drills add one ~128Mi Postgres
copy per database for a few minutes: check `kubectl top node` before a heavy local step then.

```sh
kubectl -n restore-drill get cronjobs,jobs              # one CronJob per database, the last runs
kubectl -n restore-drill logs job/<job>                 # "ok: ... restored ... in 69s, 1 tables"
kubectl -n restore-drill get clusters                   # empty between drills
```

**Reading a failed drill** (`DatabaseRestoreDrillFailed`). The failed Job is kept until the
next run; its log's last line says which step failed:

| Its log says | Cause | Fix |
| --- | --- | --- |
| `no Cluster ...` or `no ObjectStore ...` | The database or its backups went away and the CronJob is left over, or its name doesn't match the chart's `<release>-db` | `kubectl -n <ns> get cluster,objectstore,scheduledbackup`; the policy deletes the CronJob with its ScheduledBackup |
| `the copy never became healthy`, the copy's logs "no target backup found" | No base backup yet, or none the copy can read | `kubectl -n <ns> get backups.postgresql.cnpg.io`; CloudNativePG alerts, below |
| `the copy never became healthy`, errors connecting to `seaweedfs.backups.svc` or on credentials | The bucket, or Secret `drill-backup` | The backup bucket, above; `kubectl -n restore-drill get externalsecret drill-backup` (Ready True) |
| `forbidden` | The drill's RBAC (`deploy/restore-drill/restore-drill.yaml`) doesn't allow a step the script now takes | Change them together |
| `the copy wasn't created`, with `failed calling webhook` | CloudNativePG's webhook didn't answer in 36 tries, about 3 minutes when it refuses and longer when it times out (on a wake the drill and the operator start at once, PT-368). No restore was tried: it says nothing about the backups | `kubectl -n cnpg-system get pods`; once the operator is Ready, run the drill by hand, below |
| The Job never started a pod | Admission or the image volume (`kubectl -n restore-drill describe job <job>`) | The pod's events |

**From the copy off the laptop** (PT-350). Where the copy is on, `drill-copy-shortly-prod`
(`deploy/backup-copy/drill.yaml`) restores prod's database at 17:00 from the GCS bucket, with
the reader's key in Secret `backup-copy`: no backup is read from the laptop's bucket. The
image, the database's name and its owner still come from the live Cluster. When it fails,
`DatabaseRestoreDrillFailed` names `copy-shortly-prod` as the database, and its log is read as
above, with The backup copy in place of the bucket. Its log's last line, when it passes, ends
`restored from gs://<project_id>-backup-copy/shortly-prod into ...`.

A Cluster `drill-<ns>` left in `restore-drill` (the Job was killed mid-way) is removed by the
next run; to remove it now, propose `kubectl -n restore-drill delete cluster/drill-<ns>
objectstore/drill-<ns>-source`.

**Running one by hand.** First the memory check in Restore an app database (a copy is one
more Postgres on the node), then:

```sh
kubectl -n restore-drill create job --from=cronjob/drill-<ns> drill-<ns>-manual-$(date +%Y%m%d%H%M)
kubectl -n restore-drill logs -f job/drill-<ns>-manual-<...>
```

`DatabaseRestoreDrillMissing` means a database with backups has had no drill CronJob for an
hour: `kubectl get generatingpolicy restore-drill` and `kubectl -n kyverno get pods` (its
background controller does the generating). No alert counts days since the last pass
(PT-269): a drill the laptop slept through, a weekend included, is no alert. A drill that
ran and failed is `DatabaseRestoreDrillFailed`, unless
[a laptop sleep holds it back](#what-a-laptop-sleep-holds-back); CronJobs not starting at all show as
`ProvenanceCanaryFailing`.

## The database canary

`dbcanary-ops` is a database the platform owns (PT-106; `tools/dbcanary/`, registered in
`apps/dbcanary/`), so the service chart's `database.cluster` and its backups are proven
on the cluster whether or not any app uses one. It is deployed like an app's database:
same namespace label, same policies, same bucket store and network rules. `dbcanary-db` is
one instance that archives WAL continuously and takes a base backup every hour to
`s3://cnpg-backups/dbcanary-ops/dbcanary-db`. The CronJob `dbcanary-write` inserts a row
into `beats` every 15 minutes, so there is always fresh WAL and a recent row to look for
after a restore. Before its one try it waits up to 60s for the database to answer
(`pg_isready`: the name resolves and it accepts connections), so the run a laptop wake starts
doesn't fail on DNS that isn't back yet (PT-212); still no answer then, it fails with `the
database still doesn't answer after 60s`. The insert has 30s. Both bounds are `timeout`s,
which run on the monotonic clock, so a laptop sleep doesn't count toward them. The Job's
`activeDeadlineSeconds` counts wall-clock time, sleeps included, so it is only a 12-hour
backstop: at 120s, a run that finished just before a sleep failed on the wake (PT-347). It requests 128Mi for the database (limit 256Mi)
and 16Mi for the writer while it runs; what it adds to the node, measured, is on PT-106.

**Don't remove it.** The backup alert (`DatabaseBackupTooOld`) and the restore drills
target it: without it, a broken backup path goes unseen until an app needs a restore.
Removing it, or pausing it to save memory, is Emrah's call.

```sh
kubectl -n dbcanary-ops get cluster dbcanary-db              # STATUS "Cluster in healthy state"
kubectl -n dbcanary-ops get backups.postgresql.cnpg.io       # one an hour, phase completed
kubectl -n dbcanary-ops get cronjob,jobs                     # the writer's runs
kubectl -n dbcanary-ops exec dbcanary-db-1 -c postgres -- psql -d dbcanary -tAc 'SELECT count(*), max(at) FROM beats'
scripts/restore-db.sh dbcanary ops --check-sql 'SELECT max(at) FROM beats'   # a drill
```

In Prometheus: the last base backup's age in seconds, and WAL segments that failed to
archive over the last day (0 is healthy):

```promql
time() - max(barman_cloud_cloudnative_pg_io_last_available_backup_timestamp{namespace="dbcanary-ops"})
increase(cnpg_pg_stat_archiver_failed_count{namespace="dbcanary-ops"}[24h])
```

A failure here is the platform's backup path, not the canary: start at The backup bucket
and CloudNativePG alerts. A failed writer run is the database or its network policy:
`kubectl -n dbcanary-ops logs job/<job>`.

## CloudNativePG alerts

Warnings, to the platform's channel whichever app the database belongs to. None breaks
what runs: the databases serve queries without the operator, and a missing backup is missed
on the day of a restore. In the `Database...` alerts, label `exported_namespace` is the
database's namespace and `cluster` its Cluster (`<release>-db`). Rules:
`deploy/argocd/platform/files/cloudnative-pg-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `CloudNativePGOperatorDown` | The operator hasn't been scraped for 10 minutes: no failover, no scheduled backup, no change to a Cluster | `kubectl -n cnpg-system get pods`; `kubectl -n cnpg-system logs deploy/cloudnative-pg --tail=50` (add `--previous` after a crash) |
| `DatabaseBackupTooOld` | A database's last successful base backup is more than 24 hours old, or it never had one. The same 24 hours whatever its schedule. Held back while the laptop slept 45 minutes or more in the last 3 hours, so a backup that stopped warns about 3h15 after a wake | `kubectl -n <ns> get backups.postgresql.cnpg.io --sort-by=.metadata.creationTimestamp \| tail -5` (the last ones' phase); `kubectl -n <ns> describe backups.postgresql.cnpg.io <name>` (why it failed); `kubectl -n <ns> get scheduledbackup,objectstore` |
| `DatabaseBackupNotWatched` | A database has backups on (a ScheduledBackup) and Prometheus has had no backup metric from it for 30 minutes, so `DatabaseBackupTooOld` can't see it | Prometheus's Targets page (http://prometheus.localhost:8090/targets), `<ns>/<release>-db`: missing means the app's `monitoring.enabled` is off (turn it on in the app's values); down means the scrape fails (`kubectl -n <ns> get pods -l cnpg.io/cluster=<release>-db`, the NetworkPolicy on port 9187) |
| `BarmanCloudPluginDown` | The plugin's Deployment has had no available replica for 10 minutes: no database archives WAL or takes a base backup | `kubectl -n cnpg-system get deploy,pods`; `kubectl -n cnpg-system logs deploy/plugin-barman-cloud --tail=50` (add `--previous` after a crash); `kubectl -n cnpg-system describe pod -l app.kubernetes.io/name=plugin-barman-cloud` (OOMKilled, image pull, certificate volume) |
| `DatabaseArchivingFailing` | A database's last failed WAL archive has been newer than its last successful one for 15 minutes: nothing since can be restored, and no base backup is taken | `kubectl -n <ns> get cluster <release>-db -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")]}'`; `kubectl -n <ns> logs <release>-db-1 -c plugin-barman-cloud --tail=20`. "Expected empty archive" (or "WAL archive not empty"): the folder holds another Cluster's WAL, The backup bucket, A lost database; errors on access: the bucket's keys, the table there |
| `DatabaseRestoreDrillFailed` | The latest daily restore drill of the database in `exported_namespace` failed | Restore drills, above: `kubectl -n restore-drill logs job/<job_name>` |
| `DatabaseRestoreDrillMissing` | The database has backups but no restore-drill CronJob | Restore drills, above |

| What you find | Cause | Fix |
| --- | --- | --- |
| The operator's pod is there, not Ready or in a crash loop | Its logs say; OOMKilled shows in `kubectl -n cnpg-system describe pod` (its limit is in `deploy/kind/cloudnative-pg-values.yaml`) | Propose `kubectl -n cnpg-system rollout restart deploy/cloudnative-pg` |
| No operator pod at all | The `cloudnative-pg` Application | `kubectl -n argocd get application cloudnative-pg`; An Application that won't sync, above |
| No Backup objects since a certain time | The operator was down (a sleep alone raises no alert: an hourly backup comes within about an hour of the wake) | The ScheduledBackup catches up at its next run; the alert clears with the next backup |
| Backups there, phase `failed` | The bucket, its keys, or the plugin: the Backup's description names it | The backup bucket, above; `kubectl -n cnpg-system logs deploy/plugin-barman-cloud --tail=50`; an expired certificate between the two is cert-manager alerts, above |
| Backups `completed`, and the alert stays | The ObjectStore's status isn't updated, which is what the metric reads | `kubectl -n <ns> get objectstore <release>-db -o jsonpath='{.status}'`; the plugin's sidecar in the instance: `kubectl -n <ns> logs <release>-db-1 -c plugin-barman-cloud --tail=50` |

To take a backup now rather than wait for the schedule, propose a Backup object like the
ScheduledBackup's (what the `cnpg` kubectl plugin's `backup` creates; the plugin isn't
installed). Argo CD leaves it alone: it isn't in git and carries no tracking label.

```sh
kubectl -n <ns> create -f - <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  name: <release>-db-manual-$(date +%Y%m%d%H%M)
spec:
  cluster: { name: <release>-db }
  method: plugin
  pluginConfiguration: { name: barman-cloud.cloudnative-pg.io }
EOF
```

`CloudNativePGOperatorDown` with the pod running and Ready is
the scrape: Prometheus's Targets page (http://prometheus.localhost:8090/targets),
`cloudnative-pg`. A database is watched only while Prometheus scrapes its instances
(`<ns>/<release>-db` on the same page): that needs `monitoring.enabled` in the app's values,
and a database with backups on that isn't scraped raises `DatabaseBackupNotWatched`
instead of `DatabaseBackupTooOld`.

## Argo Rollouts alerts

Warnings, to the platform's channel whichever app the Rollout belongs to: an analysis that
errored is the platform's to fix, and the app's channel already hears of the aborted
canary from Argo CD (`ArgoCDAppUnhealthy`). A paused canary reaches nobody else: Argo CD
shows it as Suspended, which that alert leaves out. In the `Canary...` alerts, label
`exported_namespace` is the Rollout's namespace and `rollout` its name; in
`CanaryAnalysisErrored`, `analysisrun` is the run that errored, and the Rollout is the
run's owner as kube-state-metrics exports it (`argo_rollouts_analysisrun_owner_info`):
while kube-state-metrics is down that alert can't fire. Rules:
`deploy/argocd/platform/files/argo-rollouts-rules.yaml`.

| Alert | Means | First look |
| --- | --- | --- |
| `ArgoRolloutsControllerDown` | The controller hasn't been scraped for 10 minutes: no release to prod starts, a canary in flight neither moves on nor aborts | `kubectl -n argo-rollouts get pods`; `kubectl -n argo-rollouts logs deploy/argo-rollouts --tail=50` (add `--previous` after a crash) |
| `CanaryAnalysisErrored` | A Rollout is aborted and one of its AnalysisRuns ended in `Error`: it couldn't measure, rather than measured a bad release (`Failed`, which is the app's and doesn't alert here) | Reading an aborted canary, below |
| `CanaryPausedTooLong` | A Rollout has been paused for 30 minutes, longer than all its timed pause steps together (`canary.pauseWithoutAnalysis`, 60s a step; an app that sets pauses adding up to more will get this alert): an analysis ended `Inconclusive`, or someone paused it by hand. Part of the traffic is on the new version and nothing moves | `kubectl -n <ns> get rollout <rollout> -o jsonpath='{.status.pauseConditions}{"\n"}{.spec.paused}{"\n"}'`: `InconclusiveRun` (read the run as below), or `spec.paused` true. Then it is the app's call: propose to promote or abort it (Moving a canary by hand, below) |
| `CanaryTimedOut` | A Rollout has been past its progress deadline for 5 minutes: the new pods aren't ready, and it doesn't abort by itself. Not the service chart's Rollouts: they abort on the deadline (`progressDeadlineAbort`), which Argo CD reports as `ArgoCDAppUnhealthy` | `kubectl -n <ns> get pods -l rollouts-pod-template-hash` and `describe` the ones not Ready (image, probe, admission); `kubectl -n <ns> get rollout <rollout> -o jsonpath='{.status.message}{"\n"}'` |
| `ArgoRolloutsReconcileFailing` | The controller runs, but every pass over one Rollout or AnalysisRun (label `kind`, `exported_namespace`, `name`) has returned an error for 15 minutes: an API error, an object it can't patch, the Gateway API plugin refusing a route. That release doesn't move, and Argo CD may still show it Healthy. One error, or a burst a retry ends, doesn't alert | `kubectl -n argo-rollouts logs deploy/argo-rollouts \| grep <name>`: the `syncHandler error` lines say what it can't do. A permission or a plugin error is the platform's; a Rollout that names a Service or an HTTPRoute that isn't there is the app's values |

| What you find | Cause | Fix |
| --- | --- | --- |
| The controller's pod is not Ready or in a crash loop, the log naming the Gateway API plugin | Its init container `gatewayapi-plugin` copies the plugin from its image (`gatewayAPIPlugin`, `deploy/argocd/platform/values.yaml`), pinned by digest: a pull failure (`ImagePullBackOff` on the init container) or a wrong path in `trafficRouterPlugins` | `kubectl --context kind-shortly -n argo-rollouts describe pod -l app.kubernetes.io/name=argo-rollouts`, `logs -c gatewayapi-plugin`; a pull failure clears when ghcr.io answers again, a wrong path is a PR |
| No controller pod at all | The `argo-rollouts` Application | `kubectl -n argocd get application argo-rollouts`; An Application that won't sync, above |
| The pod Ready, `ArgoRolloutsControllerDown` stays | The scrape | Prometheus's Targets page (http://prometheus.localhost:8090/targets), `argo-rollouts` |

### Reading an aborted canary

```sh
# Why it aborted ("RolloutAborted: ... analysis phase error/failed: ..."), the step it
# stopped at, and the current release's pod hash
kubectl -n <ns> get rollout <rollout> -o jsonpath='{.status.message}{"\n"}{.status.currentStepIndex}{"\n"}{.status.currentPodHash}{"\n"}'
kubectl -n <ns> get analysisruns --sort-by=.metadata.creationTimestamp   # newest last
# The run's message, then each measurement's phase and its last error
kubectl -n <ns> get analysisrun <run> -o jsonpath='{.status.message}{"\n"}'
kubectl -n <ns> get analysisrun <run> -o jsonpath='{range .status.metricResults[*]}{.name}: {.phase} {.message}{"\n"}{end}'
```

A run is named `<rollout>-<pod hash>-<revision>-<step>`. The alert names every `Error` run
the aborted Rollout still has: one of an older revision says only that that release
errored too; the current release's runs carry the Rollout's `currentPodHash`.

| What you find | Cause | Fix |
| --- | --- | --- |
| Run `Failed`: `traffic`, `error-ratio` or a latency check `Failed` | The release: it measured, and missed a threshold | The app's team: the canary did its job. Nothing for the platform |
| Run `Error`, a Prometheus measurement's message a connection error or timeout | The analysis couldn't query Prometheus (`canary.analysis.prometheusUrl`) for longer than the checks wait it out (120 s by default) | `kubectl -n monitoring get pods`; Prometheus data, above |
| Run `Error` on `traffic`, its message an index out of range | Prometheus answers, but hasn't scraped a canary pod twice in a minute | Prometheus's Targets page, the app's ServiceMonitor |
| Run `Error` on `synthetic-traffic` | The k6 Job didn't start or didn't finish: refused at admission, its image, its deadline | `kubectl -n <ns> get jobs,pods -l app.kubernetes.io/name=canary-traffic`; `kubectl -n <ns> describe job <job>`; Admission policy refuses pods, above |

Once the cause is fixed, propose a retry (Moving a canary by hand, below): the canary
starts again from its first step (a new release does too), and the alert ends when the
Rollout is no longer aborted.

### A canary with no analysis

`cluster.sh up` fails with `canary and monitoring on, but no analysis step`, or a Rollout's
events read `Rollout step 2/4 completed (pause: 60s)` where its values have
`canary.enabled` and `monitoring.enabled`. The service chart renders analysis steps, the
ServiceMonitor and the PodMonitor only where Helm's API list has
`monitoring.coreos.com/v1/ServiceMonitor`, and under Argo CD that list is the application
controller's, built when it starts. A CRD created while its CRD watch re-lists never joins
it until a full resync hours later (gitops-engine; argoproj/argo-cd#30381), and the chart
then quietly falls back to `canary.pauseWithoutAnalysis`: canaries that check nothing.
`up` restarts the controller when a CRD is newer than it (`refresh_argocd_api_list`), so
this shows after a CRD was added to a running cluster, or when that restart failed.

```sh
kubectl -n <ns> get rollout <rollout> -o jsonpath='{.spec.strategy.canary.steps}{"\n"}'
kubectl -n argocd get application <app>-<env> -o jsonpath='{range .status.resources[*]}{.kind} {end}{"\n"}'  # no ServiceMonitor either
```

Fix (propose it, run it on a yes): restart the controller, then hard-refresh the app; it
syncs the analysis steps back in. A canary already in flight finishes on its pauses.

```sh
kubectl -n argocd rollout restart statefulset argocd-application-controller
kubectl -n argocd rollout status statefulset argocd-application-controller
kubectl -n argocd annotate application <app>-<env> argocd.argoproj.io/refresh=hard --overwrite
```

### Moving a canary by hand

Plain `kubectl`, the same patches the `kubectl argo rollouts` plugin sends (it isn't
installed). Each is a change to the cluster: propose it, and run it on a yes. Abort, retry
and promote from a pause the controller set write the Rollout's `status` subresource,
which Argo CD doesn't compare with git.

```sh
# Abort: traffic back to the stable version (plugin: abort)
kubectl -n <ns> patch rollout <rollout> --subresource=status --type merge -p '{"status":{"abort":true}}'
# Retry an aborted one, from its first step (plugin: retry rollout)
kubectl -n <ns> patch rollout <rollout> --subresource=status --type merge -p '{"status":{"abort":false}}'
# Promote one paused by hand (spec.paused true)
kubectl -n <ns> patch rollout <rollout> --type merge -p '{"spec":{"paused":false}}'
# Promote one paused on InconclusiveRun: clear the pause and move to the next step,
# <n> being .status.currentStepIndex plus one
kubectl -n <ns> patch rollout <rollout> --subresource=status --type merge \
  -p '{"status":{"pauseConditions":null,"controllerPause":false,"currentStepIndex":<n>}}'
```

## The GCP foundation

`infra/gcp/foundation/` (PT-118) is the GCP project's Terraform: its APIs, the bucket that
holds Terraform's state, the identity GitHub Actions acts as (Workload Identity Federation,
no key), the GKE nodes' service account, a monthly budget, the dataset billing exports
its costs to, and the bucket the databases' backups are copied to (The backup copy). Nothing in it touches the laptop cluster. It is
applied from Emrah's laptop with his own credentials: CI checks the code offline (ci.yml,
`terraform`) and, once bootstrapped, plans it on every merge to main and weekly
(`terraform-plan.yml`, which fails on any change: The weekly foundation plan).

It needs, once, from outside Terraform: a Google account with billing, and a project with
billing linked. Its ID is `<project_id>` below; nothing in git names it.

### Bootstrap

The state bucket is made by the configuration whose state it holds, so the first apply
keeps its state on the laptop and moves it into the bucket afterwards.

1. In the console: create the project (no organisation is fine) and link it to the
   billing account (Billing, Account management, My projects).
2. On the laptop, with `gcloud` and Terraform 1.17 (`brew install hashicorp/tap/terraform`):

   ```sh
   gcloud auth login
   gcloud auth application-default login     # the credentials Terraform uses
   gcloud config set project <project_id>
   gcloud services enable cloudresourcemanager.googleapis.com   # see below
   cd infra/gcp/foundation
   gcloud billing accounts list                # its ACCOUNT_ID, and that it is OPEN
   cat > terraform.tfvars <<'EOF'              # git-ignored
   project_id      = "<project_id>"
   billing_account = "<billing_account>"
   EOF
   ```

   Terraform reads the project through the Cloud Resource Manager API before it can turn
   any API on, and a new project doesn't have that one on: without it the first plan fails
   with "Cloud Resource Manager API has not been used in project". `apis.tf` manages it
   from then on.

   The budget is `budget_usd`, 10 by default; the billing account must be in US dollars.
   Applying it needs Billing Account Administrator on the account (its creator has it).

3. The first apply, with a local backend: `backend_override.tf` replaces the `gcs` backend
   for as long as it exists (git-ignored).

   ```sh
   export TF_VAR_region=$(yq -r .gcp.region "$(git rev-parse --show-toplevel)/platform.yaml")
   export TF_VAR_github_repository=$(gh repo view --json nameWithOwner -q .nameWithOwner)
   export TF_VAR_github_repository_id=$(gh api "repos/$TF_VAR_github_repository" --jq .id)
   printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
   terraform init
   terraform apply                           # read the plan first
   ```

4. Move the state into the bucket, then check there is nothing left to do:

   ```sh
   rm backend_override.tf
   terraform init -migrate-state -backend-config=bucket=<project_id>-tfstate
   rm -f terraform.tfstate terraform.tfstate.backup   # no .backup after a single apply
   terraform plan                            # No changes.
   gcloud storage ls gs://<project_id>-tfstate/foundation/   # default.tfstate
   gcloud billing budgets list --billing-account=<billing_account>   # "<project_id> monthly", 10 USD, thresholds 0.5, 0.9, 1.0
   ```

5. Wake up CI's plan: four repository variables (names and IDs, not secrets: there is no
   key anywhere), then run it once.

   ```sh
   gh variable set GCP_PROJECT_ID --body <project_id>
   gh variable set GCP_BILLING_ACCOUNT --body <billing_account>
   gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --body "$(terraform output -raw workload_identity_provider)"
   gh variable set GCP_CI_SERVICE_ACCOUNT --body "$(terraform output -raw ci_service_account)"
   gh variable set GCP_PR_WORKLOAD_IDENTITY_PROVIDER --body "$(terraform output -raw pr_workload_identity_provider)"
   gh variable set GCP_CI_PLAN_SERVICE_ACCOUNT --body "$(terraform output -raw ci_plan_service_account)"
   gh workflow run terraform-plan.yml && gh run watch
   ```

   Its "Who CI is" step prints `platform-ci@<project_id>.iam.gserviceaccount.com`, and the
   plan ends with "No changes."

6. Turn on the billing export (PT-143), the one step no API does: in the console, Billing,
   Billing export, BigQuery export, **Detailed usage cost**, Edit settings: project
   `<project_id>`, dataset `billing_export` (`billing.tf`), Save. It needs Billing Account
   Administrator on the account (its creator has it), and grants the export's own writer
   on the dataset itself. The first rows arrive within about a day, in the table
   `gcp_billing_export_resource_v1_<billing_account, with _ for ->`.

From then on, `terraform init` here takes `-backend-config=bucket=<project_id>-tfstate`, and
Terraform `TF_VAR_region`, `platform.yaml`'s `gcp.region`, and the repository's
`TF_VAR_github_repository` and `TF_VAR_github_repository_id` (PT-276; step 3's exports).

Only the workflows in `ci_workflows`, from main, may act as CI (`wif.tf`): today
`terraform-plan.yml`, and the weekly GKE run's `gke-e2e.yml`, `gke-reaper.yml` and `gke-run-cost.yml`. A new workflow that needs GCP
is added there, and the change applied from the laptop before the workflow first runs
(`tests/test_gke_run.py` fails on a workflow that authenticates and isn't listed). A
pull request into main never acts as CI: its `terraform-plan.yml` plans a foundation PR as
`platform-ci-plan`, a read-only account behind a pool of its own, `github-pr` (`ci-plan.tf`,
PT-342), because the PR's workflow file is its own copy. A fork's PR gets no token. A refused token fails `google-github-actions/auth`
with "The given credential is rejected by the attribute condition".

### What an infra PR would cost

Infracost's GitHub App (PT-344) comments on a PR that changes the Terraform's resources: the
monthly estimate, and its change against main. It reads the PR's files only, with no cloud
credentials and no secret of ours. Its check `Infracost` isn't required, and it is `skipped`
on a PR that changes no Terraform.

- **Read the change, not the total.** It prices every resource for a whole month (730
  hours), but a run's cluster lives about an hour a week. A second NAT gateway in the EKS
  run showed `+$33 (+9%)`, to $399 a month (#1128, the demo).
- **Usage costs** (traffic, storage) show as `-`: we give it no usage figures.
- **A red check** is one of its policies, such as its example tagging policy, which asks for
  `Service` and `Environment` tags we don't use. It doesn't block a merge. Turn a policy off
  in [its dashboard](https://dashboard.infracost.io/org/consultingcem).
- **What was really billed:** `scripts/gke-run-cost.sh` (next) for a GKE run, and Cost
  Explorer for AWS: the whole account's spend, which it can't split by run.

### What a run cost

Every resource a run makes carries its `run-id` label, and the billing export has each
resource's cost by hour with its labels, a day late. For one run, by service, before and
after credits:

```sh
scripts/gke-run-cost.sh gh-<run id>-<attempt>   # or no ID: the latest run in the export
```

It also counts what carries no label in the hours the run's labelled usage spans (Cloud
NAT, the load balancer Kubernetes made, the network): the project holds nothing but runs,
one at a time, and the databases' copy (The backup copy), a fraction of a cent an hour. `gke-run-cost.yml` runs it on Wednesdays, for Monday's run, into its
summary. In the BigQuery console, the labelled part alone:

```sql
SELECT service.description AS service, ROUND(SUM(cost), 4) AS cost
FROM `<project_id>.billing_export.gcp_billing_export_resource_v1_*`, UNNEST(labels) AS l
WHERE l.key = 'run-id' AND l.value = '<run_id>'
GROUP BY service
ORDER BY cost DESC
```

### Tear it all down

The bucket can't be deleted while it holds the state, so the state comes back to the
laptop first.

```sh
cd infra/gcp/foundation
export TF_VAR_region=$(yq -r .gcp.region ../../../platform.yaml)
export TF_VAR_github_repository=$(gh repo view --json nameWithOwner -q .nameWithOwner)
export TF_VAR_github_repository_id=$(gh api "repos/$TF_VAR_github_repository" --jq .id)
printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
terraform init -migrate-state                # the bucket's state into ./terraform.tfstate
gcloud storage rm --all-versions --recursive "gs://<project_id>-tfstate/**"
gcloud storage rm --recursive "gs://<project_id>-backup-copy/**"   # the databases' only copy off the laptop
terraform destroy                            # the budget too (the billing account's), and the billing export's dataset
rm backend_override.tf terraform.tfstate*
gcloud projects delete <project_id>          # what is left in it; undo within 30 days
gh variable delete GCP_WORKLOAD_IDENTITY_PROVIDER  # terraform-plan.yml goes dormant again
gh variable delete GCP_CI_SERVICE_ACCOUNT
gh variable delete GCP_PR_WORKLOAD_IDENTITY_PROVIDER
gh variable delete GCP_CI_PLAN_SERVICE_ACCOUNT
gh variable delete GCP_BILLING_ACCOUNT
gh variable delete GCP_PROJECT_ID
gcloud billing budgets list --billing-account=<billing_account>   # no "<project_id> monthly"
```

A destroyed identity pool is kept, deleted, for 30 days, and its ID can't be reused
meanwhile: applying again in a project that wasn't deleted, within that time, needs
`gcloud iam workload-identity-pools undelete github --location=global` first.

## The AWS foundation

`infra/aws/foundation/` (PT-154) is the AWS account's Terraform: the bucket that holds
Terraform's state, the role GitHub Actions assumes (GitHub's OIDC provider, no key), the EKS
run's cluster, node and pod roles, a monthly budget, and two account-wide defaults (S3 Block
Public Access, EBS encryption by default). It is first applied from the owner's laptop, and a
later change by CI once the owner approves it (Approve an apply, below). CI checks the code offline (ci.yml, `terraform`) and, once bootstrapped, plans
it on every merge to main and weekly (`terraform-plan.yml`, which fails on any change: The
weekly foundation plan).

It needs, once, from outside Terraform: an AWS account that holds nothing else, made with
AWS's sign-up flow. Its ID is `<account_id>` below. On the Free or Paid plan the account works in
us-east-2 only: elsewhere an EC2 or EKS call fails with "explicit deny in a service control
policy", and so does any call the plan's policies refuse.

### Bootstrap

The state bucket is made by the configuration whose state it holds, so the first apply
keeps its state on the laptop and moves it into the bucket afterwards.

1. On the laptop, with AWS CLI 2 and Terraform 1.17:

   ```sh
   aws login                                    # the default profile
   eval "$(aws configure export-credentials --format env)"   # for Terraform, this shell only
   aws sts get-caller-identity --query Account --output text   # <account_id>
   cd infra/aws/foundation
   cat > terraform.tfvars <<'EOF'               # git-ignored
   account_id   = "<account_id>"
   budget_email = "<where the alerts go>"
   EOF
   ```

   The exported credentials last about 15 minutes, and Terraform doesn't renew them: an
   apply that outlives them fails with `ExpiredToken` and leaves its state in
   `errored.tfstate`. For anything longer (an EKS run takes about 20 minutes), give
   Terraform a profile that fetches fresh ones whenever they expire, instead of the
   `eval` line:

   ```sh
   cat > ~/.aws/terraform-config <<EOF
   [default]
   region = $(yq -r .aws.region "$(git rev-parse --show-toplevel)/platform.yaml")
   credential_process = env AWS_CONFIG_FILE=$HOME/.aws/config aws configure export-credentials --format process
   EOF
   export AWS_CONFIG_FILE=~/.aws/terraform-config   # this shell only
   ```

   If an apply did fail that way: `terraform force-unlock <the lock's ID>`, then
   `terraform state push errored.tfstate`, then plan again.

2. The first apply, with a local backend: `backend_override.tf` replaces the `s3` backend
   for as long as it exists (git-ignored).

   ```sh
   export TF_VAR_region=$(yq -r .aws.region "$(git rev-parse --show-toplevel)/platform.yaml")
   export TF_VAR_github_repository=$(gh repo view --json nameWithOwner -q .nameWithOwner)
   export TF_VAR_github_subject_prefix=$(gh api "repos/$TF_VAR_github_repository" \
     --jq '"repo:\(.owner.login)@\(.owner.id)/\(.name)@\(.id)"')   # as terraform-plan.yml builds it
   printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
   terraform init
   terraform apply                            # read the plan first
   ```

3. Move the state into the bucket, then check there is nothing left to do:

   ```sh
   rm backend_override.tf
   terraform init -migrate-state -backend-config=bucket=<account_id>-tfstate \
     -backend-config=region=$TF_VAR_region
   rm -f terraform.tfstate terraform.tfstate.backup   # no .backup after a single apply
   terraform plan                             # No changes.
   aws s3 ls s3://<account_id>-tfstate/foundation/   # terraform.tfstate
   aws budgets describe-budgets --account-id <account_id> \
     --query 'Budgets[].[BudgetName,BudgetLimit.Amount]'   # platform monthly, 10.0
   aws s3control get-public-access-block --account-id <account_id>   # all four true
   aws ec2 get-ebs-encryption-by-default --region us-east-2           # true
   ```

4. Wake up CI's plan: the account and the role are names, not secrets; the alert address
   is a secret only because the repository is public. Then run it once.

   ```sh
   gh variable set AWS_ACCOUNT_ID --body <account_id>
   gh variable set AWS_CI_ROLE_ARN --body "$(terraform output -raw ci_role_arn)"
   gh variable set AWS_CI_PLAN_ROLE_ARN --body "$(terraform output -raw ci_plan_role_arn)"
   gh secret set AWS_BUDGET_EMAIL              # prompts for the address
   gh workflow run terraform-plan.yml && gh run watch
   ```

   Its AWS job's "Who CI is" step prints
   `arn:aws:sts::<account_id>:assumed-role/platform-ci/GitHubActions`, and the plan ends
   with "No changes."

From then on, `terraform init` here takes `-backend-config=bucket=<account_id>-tfstate
-backend-config=region=<aws.region>`, and Terraform `TF_VAR_region`: both are `platform.yaml`'s
`aws.region`, with the repository's `TF_VAR_github_repository` and
`TF_VAR_github_subject_prefix` (PT-276; step 2's exports).

Only a token from this repository's main branch may assume `platform-ci` (`oidc.tf`). A
pull request's token may assume only `platform-ci-plan` (`ci-plan.tf`, PT-342), which has
ReadOnlyAccess and nothing else: IAM can't check which workflow or base branch asks, so a
same-repository PR's workflow gets read, never write. A fork's PR gets no token. A refused one fails `configure-aws-credentials` with "Not authorized to perform
sts:AssumeRoleWithWebIdentity". `platform-ci` can't make or change IAM roles, so a run that
needs another role, or more for this one, is a change here, applied first. Every other role made
here is named `platform-*` and has `permissions_boundary = aws_iam_policy.boundary.arn`
(`ci-apply.tf`, PT-381): `platform-ci-apply` can't change one without it. A role refused
something its policy allows (`no permissions boundary allows the ... action`) has met that
boundary: widen it there, only by what a role needs, since every role may then be given it.

Before the apply that first makes `platform-ci-apply`, make the GitHub environment it trusts,
`foundation-apply`: GitHub makes a missing one with no protection for any workflow that names
it, and AWS sees only its name. The owner approves; only main may use it.

```sh
repo=$(gh repo view --json nameWithOwner -q .nameWithOwner)
jq -n --argjson me "$(gh api user --jq .id)" '{
  reviewers: [{type: "User", id: $me}], prevent_self_review: false,
  deployment_branch_policy: {protected_branches: false, custom_branch_policies: true}}' |
  gh api -X PUT "repos/$repo/environments/foundation-apply" --input -
gh api "repos/$repo/environments/foundation-apply/deployment-branch-policies" -f name=main
gh api "repos/$repo/environments/foundation-apply" --jq '.protection_rules[].type'   # required_reviewers, branch_policy
```

### Approve an apply

A merge that changes `infra/aws/foundation` starts `foundation-apply.yml` (PT-381). Its `plan`
job lists what would change; when CI may apply it, `apply` waits for you.

1. Open the run (`gh run list --workflow foundation-apply.yml`), read the plan in `plan`'s log,
   and compare it with the PR's "Terraform plan" comment.
2. **Review deployments**, `foundation-apply`, **Approve and deploy**. It plans again, applies
   that plan, and starts `terraform-plan.yml`, whose clean plan closes "Terraform plan awaits
   apply". Rejecting it, or leaving it, applies nothing.

- **"needs an apply from the laptop"**: the plan changes something `platform-ci-apply` may not,
  named in the run. Apply main as in the Bootstrap, the whole plan: CI applies none of it.
- **"not the one approved"**: AWS or its state changed since the plan you read. Nothing was
  applied: `gh workflow run foundation-apply.yml`, and read the new plan.
- **"main has a newer AWS foundation"**: approve the newer merge's run instead.
- **"asks nobody's approval", "admits more than main", "doesn't exist"**: the environment lost
  its protection. Set it again (below) before anything else.
- **The apply failed halfway**: what it did is in the state. Fix the cause and run the workflow
  again, or apply from the laptop, which always works.

Turning it on, once: make the environment and only then apply main from the laptop, which makes
the role (above), then:

```sh
gh variable set AWS_CI_APPLY_ROLE_ARN --body "$(terraform output -raw ci_apply_role_arn)"
gh workflow run foundation-apply.yml   # "no changes", and apply is skipped
```

`gh variable delete AWS_CI_APPLY_ROLE_ARN` turns it off: every apply is from the laptop again.

### Tear it all down

The bucket holds the state, so the state comes back to the laptop first. Destroying turns
Block Public Access and EBS encryption by default off again.

```sh
cd infra/aws/foundation
export TF_VAR_region=$(yq -r .aws.region ../../../platform.yaml)
export TF_VAR_github_repository=$(gh repo view --json nameWithOwner -q .nameWithOwner)
export TF_VAR_github_subject_prefix=$(gh api "repos/$TF_VAR_github_repository" \
  --jq '"repo:\(.owner.login)@\(.owner.id)/\(.name)@\(.id)"')   # as terraform-plan.yml builds it
printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
terraform init -migrate-state                # the bucket's state into ./terraform.tfstate
terraform destroy                            # the bucket too, with every version in it (force_destroy)
rm backend_override.tf terraform.tfstate*
gh variable delete AWS_CI_ROLE_ARN           # terraform-plan.yml's AWS job goes dormant again
gh variable delete AWS_CI_PLAN_ROLE_ARN
gh variable delete AWS_CI_APPLY_ROLE_ARN     # foundation-apply.yml goes dormant again
gh api -X DELETE "repos/$TF_VAR_github_repository/environments/foundation-apply"
gh variable delete AWS_ACCOUNT_ID
gh secret delete AWS_BUDGET_EMAIL
aws budgets describe-budgets --account-id <account_id>   # no "platform monthly"
```

To end it altogether, close the account in AWS Settings once the destroy is done.

## The weekly foundation plan

`terraform-plan.yml` plans both foundations on a merge that changes `infra/**`, and on
Wednesdays at 14:17 UTC (PT-173), so a change made in a console, or by a provider on its
own, shows within a week. Each foundation's job is dormant until it is bootstrapped.

- **A failure reaches you** as the issue "Terraform plan is red" (the `report` job,
  `scripts/terraform-plan-report.sh` through `scripts/run-issue.sh`, the nightly's
  mechanism): a red run, on push, scheduled or by hand, opens it, or comments on it while
  it's open, with the run's first red step and what each plan found
  (`scripts/terraform-drift.sh`). The next green run closes it.
  `gh issue list --search "Terraform plan in:title"`.
- **"Terraform plan awaits apply of <sha>"** is a merge that changed a foundation: its own
  run plans main against what the cloud has, which differs until you apply (PT-342). The
  PR showed the same plan as a comment (below). For AWS, approve the merge's
  `foundation-apply.yml` run (The AWS foundation, Approve an apply): it closes the issue. For
  GCP, or where that run says the laptop must, apply main from the laptop, as in
  the foundation's Bootstrap, then `gh workflow run terraform-plan.yml`: the clean plan
  closes the issue. A later merge before the apply closes it for one naming the newer
  commit; the weekly run comments on it rather than opening "Terraform plan is red".
- **A foundation PR's plan** (PT-342): a PR that changes `infra/<cloud>/foundation` gets a
  "Terraform plan" comment, edited on each push, listing what the merge would change, by
  action and address. Its changes don't fail the run; a failed plan does. It takes no state
  lock, and acts as the read-only plan identities (`infra/<cloud>/foundation/ci-plan.tf`),
  never CI's write ones. Dormant until they are applied, their variables set (Bootstrap)
  and `gh variable set TERRAFORM_PR_PLAN --body true`. A fork's PR gets no OIDC token, so it isn't planned.
- **"The ... foundation differs from main"** lists what Terraform would change, by action
  and address, no values. Read the run's plan for the attributes, then either:
  - *the change in the cloud is wanted:* bring it into git (a PR to `infra/<cloud>/foundation`
    that makes the plan say "No changes"; the merge's run closes the issue), or
  - *it isn't:* for AWS, `gh workflow run foundation-apply.yml` and approve it (Approve an
    apply). For GCP, or where that run says so, apply main from the laptop, as in the foundation's Bootstrap
    (`terraform -chdir=infra/<cloud>/foundation apply`, with the exports its "From then on"
    names), then
    `gh workflow run terraform-plan.yml` to close the issue.
- **"The ... plan failed"**, or a red step before the plan (*Who CI is*, the auth step): the
  plan couldn't run, so drift is unknown. An auth failure (`Not authorized to perform
  sts:AssumeRoleWithWebIdentity`, "rejected by the attribute condition") is usually a run
  from a branch other than main and not a PR into main (only those are admitted), or a PR's plan before its plan identities were applied, or a variable that no longer matches the
  foundation's outputs; run it again on main once fixed.

## The weekly wiki drift check

`wiki-drift.yml` reads every page of the Confluence space PLAT (its cloud ID, space and
GitHub org from `platform.yaml`) on Tuesdays at 15:17 UTC, and
by hand (`gh workflow run wiki-drift.yml`), and checks each link to a file or folder in a
repo of that org (`scripts/wiki-drift.py`, PT-222): whether it still resolves, and which
commits changed it since the page was last edited. It is a report, not a gate.
`docs/RUNBOOK.md` and `docs/DESIGN.md` change daily, so a link to them counts only through
its `#anchor` (PT-246): changed when that heading's section (subsections included) differs
from the file as of the page's last edit, and then listed with only the commits after which
that section read differently (PT-249); dead when no heading has that slug (GitHub's: the
heading lowercased, punctuation dropped, spaces as `-`). A link to them without an anchor,
or to a line (`#L10`), is never listed as changed.

- **The report is** the issue "PLAT pages drifted from the repo" (the `report` job,
  `scripts/run-issue.sh`, the nightly's mechanism): a run that finds a stale page or a dead
  link opens it, or comments on it while it's open; a clean run closes it. The run's summary
  has the full report when the issue's is cut. **Green** is a check that ran, whatever it
  found: drift is the weekly finding, and the issue carries it. **Red** is a check that
  couldn't run (Confluence refused the token or can't show it the space, a script error: any
  exit but 1 with a report) or an issue that couldn't be filed (PT-260).
  `gh issue list --search "PLAT pages drifted in:title"`.
- **A page listed under "changed"**: read its commits and decide whether the page still says
  what is true. If not, fix it with `/platform-wiki` (one page per edit). A page whose text
  still holds needs no edit, and is listed again each week until its next edit.
- **A "dead" link**: the file moved or was deleted. Point the link at where the content went
  (`git log --follow --diff-filter=R -- <path>`), or drop it, with `/platform-wiki`. A dead
  `RUNBOOK.md#<slug>` or `DESIGN.md#<slug>` is a renamed or removed heading: find its new
  name with `git log -S '<old heading>' -- docs/RUNBOOK.md`, and link that.
- **No report, the check red**: the step's log names the refused request
  (`HTTP 401 from GET <endpoint>`). A 401, 403 or 404 from `api.atlassian.com` is the token
  (the gateway answers 404 to credentials it doesn't accept, as to none: the first run,
  2026-12-12, got `HTTP 404 from GET .../wiki/api/v2/spaces`): the repository secrets `CONFLUENCE_API_TOKEN` (a scoped, read-only token with
  `read:page:confluence` and `read:space:confluence`) and `CONFLUENCE_EMAIL` (its owner).
  Make a new token in the Atlassian account's security settings, set it with
  `gh secret set CONFLUENCE_API_TOKEN` (it prompts; `gh secret set CONFLUENCE_EMAIL` the
  same), then `gh workflow run wiki-drift.yml`.

## A GKE run, by hand

`infra/gcp/gke/` (PT-119) makes one run's cluster in the foundation's project: a zonal GKE
Standard cluster on two Spot nodes in one zone, its own VPC and Cloud NAT, a backup bucket, and the
Secret Manager secrets the `platform` store reads (DESIGN.md, The GKE run). The weekly
workflow does this as CI (below); by hand it is, with the foundation bootstrapped:

```sh
cd infra/gcp/gke
RUN=manual-$(date +%Y%m%d)                   # names and labels everything: label run-id
terraform init -backend-config=bucket=<project_id>-tfstate -backend-config=prefix=gke/$RUN
terraform apply -var state_bucket=<project_id>-tfstate -var run_id=$RUN
eval "$(terraform output -json kube_context | jq -r .get_credentials)"
terraform output -json > "$RUN.outputs.json"  # what install needs (DESIGN.md, Cluster contract)
cd ../../..
# No Slack token on a run. CLUSTER_OUTPUTS also makes the platform chart own the apps'
# ApplicationSet: the apps get the run's bucket and API server, and the gke profile's
# suspendedApps (deploybot) stay off. With the run's bucket there is no SeaweedFS; the
# restore drills read the bucket by workload identity (PT-137).
CONTEXT="$(jq -r .kube_context.value.name "infra/gcp/gke/$RUN.outputs.json")" PROFILE=gke \
  CLUSTER_OUTPUTS="infra/gcp/gke/$RUN.outputs.json" SLACK=0 scripts/cluster.sh install
scripts/cloud-run.sh gke drill "$(jq -r .bucket.value.url "infra/gcp/gke/$RUN.outputs.json")"   # dbcanary's restore drill
```

Then destroy it the same day: a run is never meant to outlive its tests.

```sh
terraform destroy -var state_bucket=<project_id>-tfstate -var run_id=$RUN
gcloud compute forwarding-rules list && gcloud compute disks list   # empty: nothing a Service or a PVC left
```

A LoadBalancer Service or a PersistentVolume left in the cluster leaves a load balancer or
a disk behind, which blocks deleting the VPC: `scripts/cloud-run.sh gke drain` deletes them, and
waits until GCP has, before `destroy`.

## The weekly GKE run

`gke-e2e.yml` (PT-120) does the run above as CI, Mondays at 05:41 in Los Angeles (06:41 in
summer: the cron is 13:41 UTC) and on a merge that changes it (below): create (`terraform apply`, run ID `gh-<run id>-<attempt>`),
install the platform with `PROFILE=gke` at the commit of the last green scheduled run, by
that commit's own `cluster.sh` (after this commit's priority classes, which the apps' pods
may name and an older commit doesn't have), then the upgrade drill (`scripts/upgrade-drill.sh`, PT-338:
Argo CD moved to the run's commit as a merge moves prod's, while shortly's `/readyz` is
asked through the front door every second; with no green scheduled run, or apps off, the
run's commit is installed fresh and there is no upgrade), the checks kind's e2e runs on
every app namespace (`scripts/cloud-run.sh gke check`, the same `scripts/lib/e2e-checks.sh`;
its step 6 dry-runs a foreign image and an unreleased one of the app, and fails unless
`app-allowed-images` and `require-release-provenance` refuse them by name, PT-171, PT-257),
Alertmanager delivering the Watchdog (as kind's e2e, PT-287), the chaos drill's fault with its alert at that receiver (`scripts/cloud-run.sh gke alert-drill`, PT-303; The chaos drill), refused Slack sends' alert at that receiver (`scripts/cloud-run.sh gke slack-drill`, PT-340; The chaos drill), the canary drill
(`scripts/canary-drill.sh`, PT-304: oncall-drill v0.1.0 with canary on, in
`oncall-drill-canary`, then v0.2.0, whose `/` answers 500; red unless its AnalysisRun is
`Failed`, the Rollout aborted, the front door answers 20 of 20 after it and a k6 Job's probes
of `oncall-drill-stable` all succeed; its log quotes each), the sample limit drill
(`scripts/sample-limit-drill.sh`, PT-379; App scrape alerts), a new app's first deploy
(`scripts/cloud-new-app.sh`, PT-305, PT-341: below), dbcanary's restore drill from the run's bucket (`scripts/cloud-run.sh gke drill`, PT-137),
the node drill (`scripts/node-drill.sh`, PT-301: the node holding shortly-staging's database
primary drained while shortly's `/readyz` is asked through the front door every second, the
other node full of batch pods that must make way, PT-380;
then a sync of shortly-staging with the node still cordoned, PT-302; its last line quotes
the probes, the failed ones, the failover time and the sync's),
then the teardown, a job of its own (the job *Cloud run* is the verdict, minutes before
the run ends), which runs whatever happened before it: `drain`, `terraform destroy`,
then `leftovers`, which fails the run if anything labelled `run-id=<run>` (or made by
Kubernetes since the run began) is still in GCP. A run that never reaches its teardown is
the reaper's (below). Target: under 45 minutes. Not part of the
`ci` gate.

It is dormant until the foundation is bootstrapped: it skips without
`GCP_WORKLOAD_IDENTITY_PROVIDER`, and the provider admits it and the reaper only once
`ci_workflows` with `gke-e2e.yml` and `gke-reaper.yml` is applied from the laptop (The GCP foundation, above).

- **Where a step lives** (PT-152): `gke-e2e.yml` calls `.github/workflows/cloud-run.yml`
  with `provider: gke`, so its log shows the steps under the job *GKE e2e / Cloud run*.
  The steps are the same for every cloud and call `scripts/cloud-run.sh gke <step>` (the
  canary drill: `scripts/canary-drill.sh`); what
  is GCP's (auth and `gcloud`) is in the GKE hooks, `scripts/cloud/gke.sh` and
  `.github/actions/setup-gke`. DESIGN.md, The GKE run, lists the hooks.
- **A merge starts one** (PT-139) when it changes what the run tests: `infra/gcp/**`,
  `deploy/profiles/gke/**`, `scripts/cloud-run.sh`, `scripts/canary-drill.sh`, `scripts/sample-limit-drill.sh`, `scripts/cloud-new-app.sh`, `scripts/node-drill.sh`, `scripts/upgrade-drill.sh`, `scripts/cloud/gke.sh`,
  `scripts/lib/e2e-checks.sh`, `scripts/lib/alert-drill.sh`, `.github/actions/setup-gke/**`,
  `.github/workflows/cloud-run.yml` or `.github/workflows/gke-e2e.yml`, apps on. Everything else
  on main waits for a slot (next) or Monday. One run at a time (the `gke-e2e` concurrency group): merges during a run queue as one run, the
  newest.
- **The Wednesday and Friday slots** (PT-351): `gke-slots.yml`, at Monday's time, starts this
  run (`gh workflow run gke-e2e.yml --ref main`, apps on, as itself: a dispatch, not a
  scheduled run) only when main holds something the run installs that no run has included
  (`scripts/gke-slot.sh`): a difference under `deploy/` (not the EKS profile),
  `charts/service/`, `scripts/cluster.sh` or `scripts/lib/` since the newest run on main
  that is going on or ended green or red, whatever started it. So such a merge has a run
  within 3 days, and a week of them costs at most two runs, however many merged. Nothing
  new: its log says `nothing new` and no cluster is made. With a run going on and another
  waiting it starts none (a third would cancel the one waiting); the next slot looks again.
  `apps/` is not in the list: the apps' own pins change daily and are the apps' to prove.
  What a slot would do now, starting nothing: `gh workflow run gke-slots.yml`, then its
  summary. GitHub starts schedules hours late here (Schedule watch, above), so 3 days can
  be 3 days and some hours. EKS has no slots: its run costs more.
- **Run it on demand:** `gh workflow run gke-e2e.yml` (main only: the provider refuses any
  other ref). `-f apps=false` installs and checks the platform without the apps.
- **The node drill at one replica** (PT-301, PT-316): `gh workflow run gke-e2e.yml -R
  easypeasyops/platform --ref main -f staging_replicas=1` (`eks-e2e.yml` takes it too)
  runs shortly-staging with one pod for that run only, nothing committed, to show the
  drill can go red: one pod has no PodDisruptionBudget, so the drain takes it and the
  probes fail until it is back. Red only if that is more than `NODE_DRILL_MAX_OUTAGE` (30 s)
  in one stretch (PT-316): not yet seen under that limit. Expected red, so such a run neither opens nor closes the
  issue. It goes red only if shortly's pod was on the drained node, the one holding the
  database primary: the drill's `primary ... on <node>; shortly's pods on: ...` line says
  where they were. Check `gh run list -w gke-e2e.yml` first: a dispatch queued behind a
  running run cancels an older pending one (the `gke-e2e` concurrency group).
- **An upgrade from a given commit** (PT-338): `-f upgrade_from=<full SHA>` (`eks-e2e.yml`
  takes it too) installs that commit, which may be on any branch, and upgrades to main
  (apps on: the drill probes shortly).
  To see the upgrade drill go red, commit a change Argo CD can't apply in place (an
  immutable field, such as a Deployment's `spec.selector`) on a branch, and upgrade from
  that commit. Such a run neither opens nor closes the issue.
- **A failure reaches you** as the issue "GKE e2e is red" (PT-140, the `report` job,
  `scripts/run-issue.sh`, the nightly's mechanism): a red run, scheduled or by hand, opens
  it, or comments on it while it's open, with the run's link, its ID and its first red step
  (`job / step`). The next green run that checked the apps closes it with a comment; a
  cancelled run reports nothing. The reaper does the same with "GKE reaper is red" (a dry
  run reports nothing). Both, open: `gh issue list --search "GKE in:title"`.
  CI has no Slack credential: the bot token lives in the laptop's Keychain and the cluster's
  store, and a run installs with `SLACK=0`.
- **Read a failure:** the first red step says where. Then read every drill's result: the
  drills (from *Alertmanager delivers the Watchdog* to *The node drill*) run whatever the
  ones before them did (PT-316), each removing what it made when it fails, and the issue
  names only the first red step. A skipped drill means its setup failed: *Create the
  cluster*, *Install the platform* or (with apps) *The apps, as kind's e2e checks them*.
  A red upgrade drill doesn't skip them: they run on what it left.
  The Watchdog step and the alert drill share the `watchdog-probe` receiver, so a red
  Watchdog usually turns the alert drill red too: one failure, not two.
  - *Create the cluster*: Terraform's error; quota or the free trial's CPU cap shows here.
    A run that loses a Spot node is run again.
  - *Install the platform*: install's start-up report and the *Argo CD state* step: which
    Application isn't Synced/Healthy and why, as for kind (Argo CD alerts). An apply of the
    install's that got no answer from the new control plane (its `/openapi/v2` or another
    read timed out, or the connection was refused or reset) is tried again up to 3 times,
    each logged as `<what> try <n>: the API server didn't answer, again in <s> s:` and the
    error: a batch of the platform's CRDs (`crds: batch<n>.json`, PT-236), Argo CD's
    bootstrap (`argocd: install`, `argocd: namespace`), the platform's root and project
    (`platform: bootstrap`, `platform: project`) and the apps' (`apps: root`,
    `apps: project`) (PT-315). A run red after the fourth try, or on any other apply
    error, shows kubectl's error above the step's end. The base commit's installer
    (PT-338) may predate those retries: when its validation read of `/openapi/v2` timed out,
    that apply applied nothing, and the whole install (which only applies) runs once more after
    `install: kubectl's validation read of /openapi/v2 timed out` (`cloud-run.sh install`).
    The priority classes, applied first, are tried up to 20 times, 6 s apart.
  - *The apps, as kind's e2e checks them*: the `FAIL:` line names the namespace and check,
    followed by the namespace's state, as kind's e2e prints it.
    `FAIL: admission: <ns> admitted <image>` means that policy isn't in Deny there, or
    doesn't select the namespace (its `easypeasyops.github.io/app` label); `refused, but not
    by <policy>` quotes the refusal it got (Admission policy refuses pods, above).
  - *Alertmanager delivers the Watchdog*: as in kind's e2e (A platform PR's app e2e).
  - *A real fault's alert reaches the receiver*: The chaos drill, In the cloud runs.
  - *Onboard a ztest- app* (a job, PT-341): `new-app.py create` and `staging --no-merge`, as
    the onboarding e2e runs them, so read a red one there (Onboarding e2e). The cloud run goes
    on without it; only its new-app step turns red too.
  - *A new app's first deploy (new-app.py)* (PT-305, PT-341): that app's Application,
    `ztest-…-staging`, must be Synced and Healthy within 8 minutes, then answer 200 through
    the front door within 2. `no platform branch`: the job above made none, or this is a
    rerun of the failed jobs alone, whose app is gone: rerun all jobs. With
    `ZTEST_ONBOARDING` not `on`, and on a PR's kind drill, the app is `app-template` from
    `new-app.py --local`, as in the nightly's new-app job, and nothing on GitHub changes: it
    runs the template's newest `app-template/v*` release, and its values files go into its
    Application inline. A `new-app.py` error is then above the step's `FAIL:` line.
    `isn't Synced and Healthy`: its Application's status and the namespace's state follow,
    as for any app (Argo CD alerts; Admission policy refuses pods for a refused image).
    `no 200`: the front door (The front door). `isn't one JSON object`: the cluster's
    values the platform chart wrote into the apps ApplicationSet's template patch
    (`deploy/argocd/platform/templates/apps.yaml`) don't parse; read them with `kubectl -n
    argocd get applicationset apps -o jsonpath='{.spec.templatePatch}'`. The drain deletes
    its namespace with the apps', so it leaves nothing of its own for `leftovers`.
  - *Remove the ztest- app* (a job, PT-341): after the teardown, whatever happened. Red: rerun
    that job alone, which starts no cluster (`gh run rerun <run id> --failed`), or leave it to
    the reaper, within about 9 hours. The run's issue follows the cloud run alone, so it can
    close as green while Slack says the run is red; and the next run's upgrade starts from
    an older green run, as this one isn't.
  - *The restore drill*: the `FAIL:` line names the database (`dbcanary-ops/dbcanary-db`)
    and the step. No completed base backup or `ContinuousArchiving` not True: the database
    can't write to the bucket (its workload identity grant, `backup_principals` in
    `infra/gcp/gke`). Nothing under `gs://<bucket>/dbcanary-ops/dbcanary-db/`: the same,
    or a different `destinationPath`. No CronJob `drill-dbcanary-ops`: Kyverno's
    `restore-drill` policy. `restore drill of ... failed`: the drill's log is above the
    line; read it as Restore drills, below, says, with "credentials" meaning the copy's
    workload identity (`restore-drill` namespace, `backup_principals`), not `drill-backup`.
    The backups, Clusters and Jobs it lists follow.
  - *The upgrade from <sha>*: the `FAIL:` line says which limit broke. `isn't on <sha>`:
    an Application didn't sync the run's commit, Synced and Healthy, within
    `UPGRADE_DRILL_WAIT` (20 minutes); `scripts/platform-status.py`'s lines above it name
    each one and why, and *Argo CD state (on failure)* has the sync's error (an immutable
    field shows there). `unanswered for <n>s in one stretch`: shortly's `/readyz` failed
    longer than the node drill allows (30 s) while the platform moved. Look first at
    staging's database: `/readyz` pings it, and before `primaryUpdateMethod: switchover`
    (PT-413) its primary restarted in place, 42 and 45 s on GKE. *The commit to
    upgrade from* says which commit was installed first.
  - *The node drill*: the `FAIL:` line says which limit broke. Not 2 ready instances or
    one node: the profile's `appValues`/`frontDoorReplicas` didn't reach the cluster, or the
    node pool isn't two (PR #931). No new primary: CloudNativePG didn't switch over off the
    cordoned node (the operator's log). `unanswered for <n>s in one stretch`: shortly's
    `/readyz` failed for longer than `NODE_DRILL_MAX_OUTAGE` (30 s; the switchovers that
    passed took 11 to 16 s, PT-316), almost always the switchover itself. `no batch pod was
    evicted`: the priority classes or the drill's filler (DESIGN, Priority classes). The operator's
    `Error loading plugins` lines: it couldn't reach the Barman Cloud plugin, and stops
    reconciling until it can (the profiles run two of it, one a node). `labelled` long
    after `new primary` on the `moments` line: the operator was slow to point the
    database's Service at it (the profiles run two operators, one a node; *CloudNativePG's
    leader* names the one that led before the drain, PT-348). The codes are
    counted on the `probes:` line (000: no answer, 503: no database), the nodes, pods and
    PDBs follow, then CloudNativePG's operator log for the cluster since the cordon. Last, on
    a green drill too, *both instances since the cordon* (PT-348): when the old primary
    stopped and released its lease, when the new one took it and promoted, or a crash. The
    `plugin-barman-cloud` lines are the backup plugin's, on both instances: on the new
    primary, the files PostgreSQL asked the backup store for (`Restoring WAL file`).
    When they failed: `failed probes` gives each one in seconds from the cordon, and
    `moments` the new primary, its label, the drain's end, and the sync asked and done on the same
    clock (PT-316), so failures at the failover, the drain or the sync tell themselves
    apart; the `drain:` lines are kubectl drain's whole log (which pods it evicted). The
    node is uncordoned either way; a drain left half done changes nothing for the teardown.
    `Argo CD didn't sync`: the application controller (one replica) hadn't restarted on
    the other node, or the repo server (two) couldn't render; the *Argo CD state* step and
    `argocd` pods follow. The last phase is the operation's.
  - *Drain*, *Destroy* or *Nothing left in the cloud*: something may be left and costing money.
    Now: *Destroy* red or not reached, rerun the Teardown (below); *Destroy* green, clean up
    by hand what is named (below), as the state a rerun would read is empty.
  - *The state holds what the run made*: the state is empty though the run made a cluster, or
    didn't say how far it got. The Teardown was rerun after one that destroyed everything, or
    the state was lost: *Nothing left in the cloud*, below it, says which. Clean up by hand
    what it names.
- **Rerun the Teardown** (PT-395), when it failed on something that has passed. Alone, by its
  job's ID:

  ```sh
  gh run view <run id> --json jobs --jq '.jobs[] | select(.name | endswith("Teardown")) | .databaseId'
  gh run rerun --job <that ID>
  ```

  It tears down the cluster the run made: the run ID is the *Cloud run* job's
  (`gh-<run id>-<its attempt>`), not the rerun's own attempt. With everything already destroyed
  it is red at *The state holds what the run made* (unless *Create the cluster* had failed). If
  the first one got as far as deleting the cluster, *Kube context* may be red, and *Destroy*
  still takes the rest. `gh run rerun <run id> --failed` is not the same
  when *Cloud run* is red too: that starts a new cluster, and its Teardown destroys only the
  new one. *Nothing left in the cloud* looks for every attempt's run ID, so it is red, naming
  what an earlier attempt left: clean that up by hand, or leave it to the reaper. On GKE an
  earlier attempt's load balancer and disks carry no run ID and aren't named once its cluster
  is gone: those are the reaper's.
- **Clean up by hand**, with the run's ID from its log (`RUN_ID`) and the project's:

  ```sh
  gcloud container clusters list --filter=resourceLabels.run-id=$RUN
  gcloud container clusters get-credentials platform-$RUN --zone <zone> --dns-endpoint && scripts/cloud-run.sh gke drain $RUN
  cd infra/gcp/gke
  terraform init -reconfigure -backend-config=bucket=<project_id>-tfstate -backend-config=prefix=gke/$RUN
  terraform destroy -var state_bucket=<project_id>-tfstate -var run_id=$RUN
  cd ../../.. && scripts/cloud-run.sh gke leftovers $RUN <the run's start, e.g. 2026-11-23T13:41:00Z>
  ```

  What `leftovers` still names, delete with `gcloud compute forwarding-rules delete`,
  `gcloud compute disks delete`, `gcloud compute addresses delete` or
  `gcloud storage rm -r gs://<bucket>`, then `destroy` again: a leftover load balancer's
  firewall rule (`k8s-…`) blocks deleting the VPC, `gcloud compute firewall-rules list
  --filter=network~platform-$RUN`. A run cancelled during "Create the cluster" may have
  left the state locked and without its cluster (run 48003114109): the run is over, so
  `terraform force-unlock <the lock's ID>`, and delete the cluster with `gcloud container
  clusters delete platform-$RUN --zone <zone>` before the destroy (since the teardown skips
  the lock, it only needs that second part).
- **The reaper** (`gke-reaper.yml`) runs when a GKE run ends, every 3 hours at :23 as a
  backstop (GitHub drops most of those slots), and by hand (PT-203). It deletes what a run left that is
  older than 3 hours, by gcloud alone (`scripts/cloud-run.sh gke reap`): clusters, load
  balancers, addresses, disks, secrets and buckets with a `run-id` label or made by
  Kubernetes, the `platform-<run>` VPC, and the runs' state under `gke/` in the state
  bucket. Each deletion is a `reap <kind> <id>` line in the log and the run's summary,
  except the state: every run leaves it, a clean one too, so it is a `drop state <id>` line
  and doesn't make the reap red (PT-202).
  **A red reaper means it deleted something else** (the issue "GKE reaper is red"): a run's
  teardown didn't happen. The run ID
  is in the names; find that run (`gh run list --workflow gke-e2e.yml`) and why it
  stopped. `gh workflow run gke-reaper.yml -f dry-run=true` lists without deleting; by
  hand, `STATE_BUCKET=<project_id>-tfstate scripts/cloud-run.sh gke reap --dry-run`.
  The reap after a run keeps the 3 hours: it takes older runs' leftovers, not that run's,
  which its own teardown handles, and so spares a cluster made by hand. A run that died
  before its teardown is reaped by the first reap after its 3 hours: the next run's end
  or a cron slot. `gh run list --workflow gke-reaper.yml --event workflow_run` lists the
  reaps that runs started.
- **If the reaper fails** (red with an error, not a list of deletions): a delete was
  refused, often because something still refers to it (a firewall rule to its network, a
  disk to a VM). Its log names the last `reap` line; clean that run up by hand as above,
  then run the reaper again until it is green.

## The weekly EKS run

`eks-e2e.yml` (PT-158) is the weekly GKE run on EKS: the same `cloud-run.yml` steps (the canary drill among them, PT-304) with
`provider: eks` (`infra/aws/eks`, `PROFILE=eks`, the hooks `scripts/cloud/eks.sh` and
`.github/actions/setup-eks`), its state under `eks/<run>/` in `<account_id>-tfstate`. It
skips without the repository variable `AWS_CI_ROLE_ARN` (The AWS foundation, above); the
CI role admits a token from main only. Target: under 45 minutes, teardown included. Not
part of the `ci` gate. Mondays at the GKE run's time (13:41 UTC), so both run on the same
commit, and on a merge that changes what it tests: `infra/aws/**`, `deploy/profiles/eks/**`,
`scripts/cloud-run.sh`, `scripts/canary-drill.sh`, `scripts/sample-limit-drill.sh`, `scripts/cloud-new-app.sh`, `scripts/node-drill.sh`, `scripts/upgrade-drill.sh`, `scripts/cloud/eks.sh`, `scripts/lib/e2e-checks.sh`,
`scripts/lib/alert-drill.sh`, `.github/actions/setup-eks/**`, `.github/workflows/cloud-run.yml` or
`.github/workflows/eks-e2e.yml`. One at a time (the `eks-e2e` concurrency group). A cluster
made by hand in the account (a laptop run) collides with it on the secrets' names, and the
reaper deletes it after 3 hours: destroy it within that.

- **Run it on demand:** first check that no cluster is up in the account (a laptop run's
  `grafana-admin` secret would make the apply fail), then dispatch from main:

  ```sh
  aws eks list-clusters --region us-east-2
  gh workflow run eks-e2e.yml          # -f apps=false: the platform alone
  ```

- **Both clouds on one commit:** `cloud-runs.yml` runs after every GKE or EKS run and
  writes a table of both clouds' runs on that commit (result, duration, link) into its
  summary (`scripts/cloud-pair.sh <sha>`, also by hand). The weekly schedule starts both on
  the same commit, so the second to finish shows the pair.
- **A failure reaches you** as the issue "EKS e2e is red" (as GKE's, `scripts/run-issue.sh`)
  and, once the repository secret `SLACK_BOT_TOKEN` holds the Alertmanager bot's token, in
  `#platform-alerts` (`scripts/ci-slack.sh`), as does a red GKE run or a red reaper of
  either. Set it from the laptop's Keychain, never pasted:

  ```sh
  security find-generic-password -s easypeasyops-slack-bot-token -w | gh secret set SLACK_BOT_TOKEN
  ```

- **Read a failure:** as the GKE run's, above. EKS's own: *Credentials and tools (eks)*:
  the role refused the token (not from main, or `AWS_CI_ROLE_ARN` wrong). *Create the
  cluster*: an `AlreadyExists` on a secret is another run's (or the laptop's) still there.
  *Drain*: the line names what AWS still has after 15 minutes, `load-balancer`,
  `target-group`, `security-group` (the Load Balancer Controller's, tag
  `elbv2.k8s.aws/cluster=platform-<run>`) or `volume` (EBS CSI's, tag `run-id`).
  *Nothing left in the cloud*: everything tagged `run-id=<run>`, the controllers' resources
  and the backup bucket, by kind and ID. Anything left is costing money: clean up now.
- **Rerun the Teardown** as the GKE run's, above (PT-395): its job alone destroys the cluster
  the run made, whichever attempt the rerun is. While *Destroy the cluster* hasn't been green,
  try it before cleaning up by hand: it acts as CI's role, which the cluster admits.
- **Clean up by hand**, on the laptop's AWS credentials (The AWS foundation, above). A
  cluster a CI run made admits only CI's role, so the laptop's `kubectl` is refused ("the
  server has asked for the client to provide credentials", 2026-12-27) and can't `drain` it
  (PT-309). Let the reaper take the run: it needs the aws CLI only. It takes every run in the
  account, so only with no other run up:

  ```sh
  export AWS_REGION=$(yq -r .aws.region platform.yaml)   # the project's one region (PT-276)
  export STATE_BUCKET=<account_id>-tfstate REAP_AFTER_HOURS=0
  scripts/cloud-run.sh eks reap --dry-run   # lists what it would delete
  scripts/cloud-run.sh eks reap             # deletes it; red when it deleted something
  scripts/cloud-run.sh eks leftovers $RUN - # RUN: the run's ID from its log (`RUN_ID`)
  ```

  A cluster made from the laptop admits it: drain and destroy that one.

  ```sh
  aws eks update-kubeconfig --name platform-$RUN && scripts/cloud-run.sh eks drain $RUN
  cd infra/aws/eks
  terraform init -reconfigure -backend-config=bucket=<account_id>-tfstate \
    -backend-config=key=eks/$RUN/terraform.tfstate -backend-config=region=$AWS_REGION
  terraform destroy -var state_bucket=<account_id>-tfstate -var run_id=$RUN -var region=$AWS_REGION
  cd ../../.. && scripts/cloud-run.sh eks leftovers $RUN -
  ```

  If the cluster is already gone, skip the drain. A security group or network interface the
  controller left blocks deleting the VPC: delete what `leftovers` names
  (`aws elbv2 delete-load-balancer`, `aws ec2 delete-security-group`, `aws ec2
  delete-volume`), then `destroy` again.
- **The reaper** (`eks-reaper.yml`) runs when an EKS run ends, every 3 hours at :53 as a
  backstop (GitHub drops most of those slots), and by hand (PT-203). It deletes, by the aws CLI alone,
  every run that began more than 3 hours ago, a run's age being its oldest cluster, NAT gateway, volume, secret,
  bucket or state: the controller's NLBs, node groups and cluster, target groups,
  instances, NAT gateways and addresses, volumes, launch templates, secrets, the backup
  bucket, the VPC and what is in it, then the run's state. Each is a `reap <kind> <id>`
  line, except the state, which every run leaves (a `drop state <id>` line, not counted:
  PT-202); red means it deleted something else (the issue "EKS reaper is red", and Slack):
  find the run (`gh run list --workflow eks-e2e.yml`) and why its teardown didn't happen.
  A dispatch is a dry run unless `-f dry-run=false`. If it fails on a delete, AWS's error
  names what still refers to it; clean up by hand as above, then run it again. If an AWS
  listing fails (throttling, an expired token), it stops there and keeps the run's state, red
  with `eks.sh: listing <what> failed` (PT-328): every listing is taken once before a run's
  first deletion, so that is nearly always with nothing deleted. Run it again.
