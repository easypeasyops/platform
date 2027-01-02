# servicemonitor

A page that shows, at a glance, whether Prometheus sees every app and platform tool on the
cluster: every ServiceMonitor, PodMonitor and Probe, its scrape targets, alerts and SLO
error budget (PT-51). It serves the Overview tab (`/`), the Graph tab (`/graph`) and the
Monitors tab (`/monitors`;
`?q=` and `?show=problems|apps|platform` filter it; `/apps/<app>` is a link to one app's
monitors), both rendered on the server from `app/templates/`, and `/api/monitors`: every
monitor joined with its scrape targets, as JSON.

It lives in the platform repo, and is built, released, admitted and run like any other
app: the image `ghcr.io/easypeasyops/platform/servicemonitor`, deployed with a released
service chart.

## Develop

From `tools/servicemonitor`:

```bash
uv run pytest                 # tests, with coverage
uv run playwright install --only-shell chromium && uv run pytest tests/test_layout.py  # layout, in Chromium
SHOTS=<dir> uv run pytest tests/test_layout.py -k nothing_overlaps  # each tab as a PNG: desktop and phone, light and dark
uv run ruff format --check . && uv run ruff check . && uv run mypy app tests
docker build -t servicemonitor:dev . && scripts/smoke.sh
```

`/api/monitors` reads the Kubernetes API (`KUBERNETES_URL`, by default the cluster's own,
with the pod's ServiceAccount) and Prometheus (`PROMETHEUS_URL`, by default
`http://kps-prometheus.monitoring.svc:9090`). Against the laptop cluster, from outside it:

```bash
kubectl --context kind-shortly proxy &   # 127.0.0.1:8001, read with your own access
KUBERNETES_URL=http://127.0.0.1:8001 \
PROMETHEUS_URL=http://127.0.0.1:8001/api/v1/namespaces/monitoring/services/kps-prometheus:9090/proxy \
ALERTMANAGER_URL=http://127.0.0.1:8001/api/v1/namespaces/monitoring/services/kps-alertmanager:9093/proxy \
  uv run uvicorn app.main:app --port 8000
```

The page links each monitor to Grafana (dashboards, and the logs in Explore), Prometheus's
alerts and its Argo CD Application, at `GRAFANA_LINK_URL`, `PROMETHEUS_LINK_URL` and
`ARGOCD_LINK_URL`: where a browser reaches them, by default the laptop's front door
(`http://grafana.localhost:8090`, `http://prometheus.localhost:8090`,
`http://argocd.localhost:8090`). The side bar also links Headlamp (PT-410) at
`HEADLAMP_LINK_URL`, by default `http://headlamp.localhost:8090`; set it empty where the
cluster has none, and the link isn't shown.

`/api/status` (`app/status.py`) adds, for each of those monitors, the alerts firing on it
and the error budget its SLOs have left (the series the platform's SLO dashboard shows),
and the summary line: monitors, targets up and down, alerts firing, lowest budget, and
each namespace's replicas and containers. It reads Prometheus (`/api/v1/alerts`, `/api/v1/rules`, nine queries), and Alertmanager's
`/api/v2/alerts` for which of those alerts it is inhibiting (PT-372). Left out everywhere: Watchdog,
alerts with severity `none` (helpers, never sent) and the inhibited ones (held back because
of another alert). A silenced alert is still listed. While Alertmanager doesn't answer, the
inhibited ones are listed too: one too many beats a problem hidden.

The Monitors tab (PT-404) is a card per namespace and, in it, a tile per monitor: its name,
its kind (SM a ServiceMonitor, PM a PodMonitor), a square for each target, drawn as on the Overview (outlined is up,
filled with a × is down) and how many are up; "no targets" and "targets unknown" are
said in words and have no square. Picking a tile shows that monitor in one panel, beside
the cards on a wide window and under them on a narrow one, which keeps its place and size
whichever monitor is picked: its targets with their last scrape, duration and error, how it
scrapes (selector, interval, job), its alerts, its error budget and its links. The address
names the monitor picked (`/monitors#<kind>/<namespace>/<name>`), so a link to one, such as
the Overview's, opens it. The panel shows both kinds of alert: one on a job the monitor
scrapes, and one that is only in a namespace
it scrapes, dimmed; the lowest budget as a bar, below zero as its real number. A budget
counted over fewer than 1000 requests (a rebuilt cluster's first hours) isn't shown: the
panel says so instead, and neither it nor the Graph tab marks a problem for it.

The Overview opens with a sentence on what needs you ("3 namespaces and 1 platform component
need you.", or "Nothing needs you" when every namespace and component is Healthy), then a line
for each namespace and component that is Down or Alert, Down first, with why: targets not up,
a monitor without targets, pods short, restarts, a CronJob late or failed, the alerts firing
on it, an SLO whose budget is spent. Below it, the Unknown ones by name; the Healthy ones aren't listed (PT-398).
An item with an alert of its own firing also has a line on what changed before it
(`app/changes.py`, PT-362): the last Argo CD sync in its namespace (or of the Application an
`ArgoCD*` alert names) in the 24 hours before the alert started, and the pull requests merged
in the 30 minutes before that sync. With several alerts, it is about the one that started
last. A hint, not a cause; the other kinds of problem have no start that outlives a restart,
so they get no line. No sync in those hours says so, with how many of them Prometheus has
data for; a read that fails leaves a note of what is unknown. The page doesn't wait for a new
alert's line (PT-432): it is read in the background, and is there from the next load.
Items that began with one cause are folded under it: a closed line with the cause, when, and
how many, that opens (`app/groups.py`, PT-363). The causes, in order: the laptop woke (a hole of
5 minutes or more in Prometheus's scrapes of itself), the node, the API server, the front door.
An item folds only when all its reasons are of a kind the cause explains and began with it, from
1 minute before to 5 after, and only with another: a failed Job, a late CronJob, a spent budget
or a monitor without targets keeps it on its own line. After 30 minutes awake since its wake, a
problem isn't the wake's any more. Nor is a target or a pod grouped that this servicemonitor
first saw in its first 10 minutes: it may be older. The headline counts them all, and
`/api/problems` doesn't group.
Then the namespaces' tiles, and under them the last 24 hours. A refresh keeps what the reader opened.

The Overview tab is the same data at a glance: a tile per namespace that has a
monitor, a scrape target, a workload or a CronJob (PT-360), marked by its worst monitor (Down: a target that isn't up, or a monitor with no targets; else Alert:
an alert on a job a monitor scrapes, or an SLO with no budget left; else Healthy). A tile
shows only its name and a colour: green for Healthy, yellow for Alert, red for Down, black when a workload has
no pod ready, a dashed border and no colour for Unknown. It is yellow too for an alert
that is only in the namespace, an error budget at 10% left or less (`NEAR` in `app/pages.py`)
and a container at 90% of its memory or more (`HIGH` in `app/containers.py`): these don't
change the namespace's state, so the verdict and the heading don't count them. The colour's
word shows on hover and is read aloud by a screen reader; what is wrong is in the details:
pods ready and memory under Workload, "N/M up" beside Monitors, "N/M on time" beside CronJobs.

The tiles are one list, by name, until the reader picks a "Group by" above them (PT-420). The
choice is in the address (`/?group=status`), so it stays over a refresh and can be linked to;
any other value is the one list. A box has a pill for the worst state in it, except by status, where its title says it. The choices
(`GROUP_BY` in `app/pages.py`):

- **Status** (`status`): a box per state, the worst first; no pod ready is in Down.
- **App** (`app`): a box per app, then one per group of the platform's components
  (PT-418). Its pill is the worst of its components and its tiles. The groups are the `[[group]]`s of
  `app/components.toml`; a platform namespace none of them names is in the last, "Kubernetes
  and other tools".
- **Environment** (`environment`): by the namespaces' label, prod first and the platform's,
  which have none, last.
- **Argo CD project** (`project`, PT-407): by name, then the namespaces no Application deploys
  into ("No Argo CD project"). A namespace is in the project with the most Applications
  deploying into it, read from the Argo CD metrics the profile already has. When those are
  unknown it is the one list and a line says so: no namespace is said to have no project.

A namespace's name opens its details under the tiles, on its tile and in the list of what needs
you (`templates/_detail.html`); a platform component's opens the component's (PT-421, below).
A prod namespace's say "behind staging" beside its state when it runs another image than its
app's staging, and nothing when either image is unknown. A namespace's are
two tabs, **Alerts & warnings**, which every tile opens on, and **Information**; a refresh keeps the
one picked.

Alerts & warnings, with how many there are on its tab, says why the tile is yellow, red or black
(`_reasons` in `app/pages.py`): a line for each thing wrong, with a link to the Grafana dashboard that
shows it where there is one (`_dashboard`): the alert rule's own (`dashboard_url`), why an SLO's
alert fires (`/d/slo-alert`), or the
component's, pod's, workload's or volume's the alert names. Its **Details** fold has what it is now and the
condition that gives it that colour, and stays open over a refresh. For an alert that is its rule's own PromQL, how long
it must hold and what it reads now, without the alternatives (`or`) that value rules out (Prometheus's
`/api/v1/rules`; while that doesn't answer, the alert is listed and its condition is said to be unknown).
A yellow tile whose state is still Healthy says so there.

Information starts with its profile (PT-401), three groups of facts: what it is (its app and its environment,
a row each, from its labels (PT-405); a platform namespace has neither and says so; its age, the image digests its `app` containers run), where it comes from
(the Argo CD projects and Applications that deploy into it, whether each is Synced and
Healthy, and the source), and its guardrails (the pod security level it enforces, how many
NetworkPolicies it has, how many pods its disruption budget lets go down). Then five parts
that are always there, in the same place and of the same size whichever tile is picked (one
with more to say scrolls inside itself), so the eye needn't
move: the workload (pods and
how far they scale, restarts, memory, CPU used beside what is requested, the database's
connections and lag); each SLO's budget left, its objective beside it; its requests (a
minute now, a line of the last 24 hours, how fast half and 99% were answered in the last
hour: `app/profile.py`) over its 5xx answers by route in the last 5 minutes, 15 minutes,
hour and 24 hours (`app/failed.py`); its CronJobs; and its
monitors, with a square per scrape target (up an outline, down solid, larger and marked with
a ×) that links to its monitor on the Monitors tab. A part with nothing says so ("none", "no SLO here",
"no request metrics here"), and one whose source didn't answer says unknown. The details
link to the namespace's dashboards, its logs, the `Logs` dashboard for it (PT-392), its
alerts, its Argo CD Application and the Monitors tab filtered to it. The picked tile is in
the address (`/#d-shortly-prod`), so it can be linked to, and it stays open over the 15 s
refresh until it is closed. The last 24 hours (`app/history.py`): per hour, the
Applications Argo CD synced (`argocd_app_sync_total`; focus or hover an hour for which, a
failed sync in red) and the most targets down and alerts firing at any moment in it (three
range queries, cached a minute), an hour Prometheus has no data for marked as such, not as
0. An hour with a number is a bar, as tall as that number against its row's highest (PT-394). Each deploys hour also names the pull requests merged in it across easypeasyops (GitHub's
search API; egress to api.github.com in `deploy/envs/ops.yaml`), and an hour the on-call
agent merged in is ringed: its PR titles start `oncall: ` (PT-230), a person's don't. What the page doesn't
know is Unknown, never Healthy.
Four of the profile's rows are links where the address can be worked out, and plain text where it can't
(PT-406): the Argo CD project opens that project in Argo CD, the state opens its Application
(with several, the project's list), and the source and the image open GitHub's page for the
repository or the `ghcr.io` package. Another registry's page isn't guessed.

`/?at=2026-12-21T18:20:00-08:00` is the Overview as it was then, for reading back an incident
from a link (`app/past.py`, PT-365): a past time with its offset, else a 400. It says which
moment it shows, doesn't refresh, and puts nothing of then in what the live page has cached (it reads today's
monitors and targets from there).
The alerts are Prometheus's `ALERTS` series and the targets its `up`, as its alerts and
targets APIs have no past. What it can't show:

- the monitors, namespaces and labels of then: the Kubernetes API has only today's. A target
  goes to the monitor that scrapes the same endpoint today; a monitor with no target then is
  Down only if it already existed and has one today, else Unknown;
- which problems began together (`app/groups.py`): every item is on its own line;
- an alert's summary, condition and runbook link, and a target's error;
- which alerts Alertmanager was inhibiting: they are listed, as in the last 24 hours' alerts;
- what changed before a problem; its links open the pages as they are now;
- a time Prometheus has no data for (asleep, or older than it keeps): Unknown, never Healthy.

`/api/problems` is about now only.

A target is in the tile of the namespace it runs in (its `namespace` label), wherever its
monitor is: Kyverno's are kyverno's, though argocd holds the monitor (PT-361). The front
door's probes, whose targets are hostnames, are in envoy-gateway-system's, where its proxies
run (and so are the alerts on them, though `/api/problems` gives an alert's own `namespace`
label). A monitor without targets is in the one namespace it selects, else in its own
(`app/places.py`). A namespace's alerts are the ones about it, and those with no namespace
on a job scraped there. The Monitors tab groups by
the monitor's own namespace; filtered to a namespace, it also shows the monitors that scrape
it from elsewhere.

A namespace that no monitor is in or scrapes is marked by its pods, containers and CronJobs alone. An
app's details say "no monitor" under Monitors: a note, never a problem by itself, so
it isn't in `/api/problems`. The Monitors tab names it in one line under the cards, as a namespace
with no monitor of its own; its pods, restarts, memory and CronJobs are in its details on the Overview.

Each namespace's details say its pods ready against
desired: its Deployments', StatefulSets' and Argo Rollouts' replicas and its CloudNativePG
databases' instances, from kube-state-metrics and the Rollouts controller in Prometheus
(four queries, `REPLICAS` in `app/status.py`; Jobs and CronJobs are left out, and so are a
suspended app's database and a restore drill's scratch one, which has nothing ready while
it restores: the drill's CronJob says whether it worked). A workload with none ready makes it Down at once; one short for the whole
last minute makes it Alert (`min_over_time` over a 1m subquery, in PromQL), so a rollout's
brief dip shows in the count only.

Its details also say "restarts N in 1 h", "OOM killed" when a container's last end was an OOM kill
in the hour, and "memory P% of limit": the container closest to its memory limit
(`app/containers.py`: kube-state-metrics and cAdvisor in Prometheus, four queries). A
restart or an OOM kill in the hour makes its tile Alert; memory near the limit (90%) turns the tile yellow
and is not alerted on. The laptop's node reboots after a night asleep and every pod restarts with
it, so restarts are counted from 10 minutes after the node's boot (node-exporter's
`node_boot_time_seconds`), over at most the last hour.

The Overview also reads each namespace's failed requests (`app/failed.py`, PT-394): its 5xx
answers by route and status over the last 5 minutes, 15 minutes, hour and 24 hours, all its
requests over the same windows, and each SLO's objective. They come from the apps' own
`http_requests_total`, the metric the SLO rules count, in nine queries kept for a minute.
The kubelet's probes (`/healthz`, `/readyz`) and Prometheus's scrape (`/metrics`) are left
out: no user asks for them. The chart's dashboard leaves out the same three, the apps' SLOs
the probes; a pod that isn't ready shows in its details' pods. A count can be one short for
each pod that started in the window, whose first sample has nothing before it to count from. A namespace whose app exports no such series
has none to show, which is not the same as no failure; Prometheus not answering is unknown.

The profile, the requests and the workload's CPU, scaling and database come from
`app/profile.py` (PT-401): 17 instant queries kept for a minute, each answering for every
namespace at once over series Prometheus already scrapes (the apps' request metrics,
kube-state-metrics, cAdvisor, CloudNativePG, Argo CD), read only while an Overview is open.
The rate is the last 5 minutes', the speed the last hour's: a namespace with no request in
the hour says "no requests in the last hour", never 0 ms. The day's line is broken where
Prometheus scraped nothing (the laptop asleep). CPU is beside what the running pods request,
since the apps set no CPU limit. A fact Prometheus has no series for says "none"; when it
didn't answer, or has nothing from the fact's source (no namespace's creation from
kube-state-metrics, no Application from Argo CD), "unknown". The Overview's summary adds the
cluster's two facts from the same read: how long until its first certificate expires and how
full its fullest node's memory is, "?" when unknown. The owner, the alert channel, the
hostname and the secrets aren't shown: nothing records the first two, and reading the others needs a wider role.

A namespace with CronJobs says "S/N on time" beside CronJobs in its details, which
list each one: its state, last success, next run, schedule and a latest Job that failed (the Monitors tab leaves them to the Overview, PT-404; `app/cronjobs.py`, six
kube-state-metrics queries and the platform's sleep signal; no Kubernetes API call). One is late when its last success is
older than two schedule intervals (worked out from its schedule), and failed when its
latest Job has failed pods and no succeeded one and was created within two intervals; either
makes its row Alert. While the laptop slept 45 minutes or more in the last 3 hours
(`platform:slept_last_3h`, PT-266), a late one is "late, the laptop slept" and Unknown, not
a problem (PT-267). That lasts about 2h15m after the wake, and also after a Prometheus
restart: a job whose next run comes later shows late again until it runs. One that has never succeeded is
Unknown, never on time; a suspended one is named, not counted. A next run in the past means the run before it was missed.

A platform component (Argo CD, the front door, Kyverno, ...) has details of its own
(`templates/_component.html`), whatever the tiles are grouped by: one key signal, a PromQL
query's number (`app/components.py`), its box's namespaces, its alerts firing, its monitors with
a square per target, and a dashboard link. Its name opens them, in the list of what needs you
and in its box, which has only names, states and tiles (PT-421). Which monitors, alerts, dashboard
and queries are a component's is `app/components.toml`, not code: a new component is a new
`[[component]]` there, naming its `[[group]]`. The app checks the file when it starts and stops on a mistake,
saying what it is. It is marked by the rows' rules (Down also for a monitor the file
names that doesn't exist); a query that fails leaves it Unknown, with the error.

The Radar tab (`/radar`, `app/radar.py`, `templates/radar.html`) is the platform's weekly self-assessment,
read from `docs/radar/scores.json` on `main` (`RADAR_URL`, by default its
raw.githubusercontent.com address), cached for an hour, so a week merged there shows within
the hour without a release. The newest week is a radar over the target ring at 5, the week
before it dashed, and a list weakest first (what a screen reader gets), with a link to the
full radar (`RADAR_LINK_URL`). A file that can't be fetched or read hides the panel, with
one line saying why, and is asked for again after a minute. In the cluster that takes egress
to GitHub on 443 (`deploy/envs/ops.yaml`).

The Graph tab (`/graph`, `app/graph.py`, `templates/graph.html`) shows how the cluster
fits together, from nineteen Prometheus queries, and its network policies from the
Kubernetes API. The entry point:
every LoadBalancer Service and the address its load balancer gave it, the front door first
(`kube_service_status_load_balancer_ingress`: on kind an address on Docker's network, with
the laptop's forwarders under it; on a cloud its public IP or name; none is Down). The
request path, drawn: the front door to each HTTPRoute, with its hostnames, its requests
per second, 5xx share and p95 latency over 5 minutes, to its backend Services and their
ready pods. The routes come from the HTTPRoute objects, not from Envoy's traffic, so a
route nobody has used yet shows at 0 req/s: kube-state-metrics exports each route's
hostnames and its first rule's backend Services (`gateway_httproute_hostname_info`,
`gateway_httproute_backend_info`) and which Service each EndpointSlice belongs to
(`kube_endpointslice_labels`), all from `deploy/kind/monitoring-values.yaml`. A route is
coloured by the worst of three things: any 5xx is Warn, and so is an SLO in its namespace
with less than 25% of its error budget left; an SLO whose budget is spent (below 0) is
Down, and so is a route Envoy has no healthy endpoint for
(`envoy_cluster_membership_healthy`). So a route that is slow but not failing shows when it
spends a latency budget.
A route's namespace with no SLO is coloured by its 5xx alone. And each node,
with every pod by namespace and workload (ready, not ready, completed or failed), and the
API server the cluster reports, up, with its request rate and 4xx and 5xx share.

Each node's card has a memory bar against its allocatable memory
(`kube_node_status_allocatable`): the fill is memory used (node-exporter's MemTotal less
MemAvailable, from the node-exporter pod on that node), the tick is what running pods
request (`kube_pod_container_resource_requests`, the "Allocated resources" requests of
`kubectl describe node`). The line under it gives the same numbers in GiB and percent, and
the room left: allocatable less the larger of used and requested, so neither what is in use
nor what is promised. Used above 85%, or requests above 100% (overcommitted: the scheduler
has promised more than the node has), is Warn; used above 95% is Down. A query that fails
leaves its number unknown, with the error above the page. No CPU: memory is what has taken
the laptop cluster down.

From the Graph tab, an SLO alert's route and namespace are one click away, under
`GRAFANA_LINK_URL` (above). A route opens its app's SLO dashboard (`/d/<app>-slo`) on its
namespace, when Prometheus has the route's SLO rules, and otherwise the front door's
dashboard (`/d/front-door`), which has every route. A namespace, in the drawing and on a
node's card, opens its last hour of logs: Grafana's Explore on VictoriaLogs, whose own UI
the browser can't reach (it has no login, so only Grafana, Prometheus and the collector
may). The screen reader's list of routes carries the same links.

Under the request path, the network policies (`app/netpol.py`, `templates/_netpol.html`,
PT-132): per namespace, each NetworkPolicy, the pods it selects, and the edges it allows,
in from namespaces, pod selectors and CIDRs and out to the same, with their ports. A
namespace with a policy that selects every pod and lets nothing in is marked default-deny
ingress, the platform's intent for an app's namespaces; every pod that no policy selects is
marked open, since it may send and receive anything. The edges are declared, not observed:
they come from the NetworkPolicy objects (the Kubernetes API, read through
`rbac.clusterRead`), so they say what the policies allow, not what traffic flows or whether
the network plugin enforces them (the chaos drill checks that). Pods and their labels come
from `kube_pod_labels`, every pod label being allowed in `deploy/kind/monitoring-values.yaml`.

The Skills tab (`/skills`, `app/skills.py`, `templates/skills.html`) shows the platform's
Claude skills and agents, read from `.claude/catalog.json` on `main` (`SKILLS_URL`, by
default its raw.githubusercontent.com address), which `scripts/gen_skill_catalog.py` writes
and CI keeps fresh. It is a board that answers "which skill, when": a lane per stage of
platform work, in its order (Plan, Build, Ship, Run & fix, Document), from each skill's
`stage:` frontmatter. A card per skill says what it does (its description up to "Use
when"), the phrases that start it (the first three, the rest folded), the skills it hands
off to as "Then →" chips, and links its file; the agents sit in a strip above, with the
skills they can run. A skill without a stage the tab knows lands in "Other", so nothing is
hand-kept. The catalog is cached for a day (a minute after a failure), so a skill merged
to `main` shows within a day, without a release. It isn't from the cluster, so it shows while the cluster doesn't answer,
and isn't replaced on the 15 s refresh. A catalog that can't be fetched or read leaves one
line saying why. Same egress as the radar.

The Learn tab (`/learn`, `templates/learn.html`, PT-218) animates a deploy from push to
pods in eight stages: push, CI checks, release tag, build and sign, digest PR, Argo CD
sync, admission, pods ready. Each stage lights its part of one hand-drawn SVG and shows one
sentence and the PLAT page or repo file behind it; Back, Next, the stage buttons and the
arrow keys move through them, and "Play from the start" runs them all. CSS keyframes, a few
lines of JS, no library. The keyframes only give where a shape starts, so with
`prefers-reduced-motion` each stage is its finished still. Fixed text, not from the
cluster: PLAT's "How a deploy reaches prod" links to it.

The tabs share `templates/base.html`: the side bar (the tabs, the cluster's state apart from
what is about the platform: Skills, Radar and Learn; the Monitors tab's count of
the monitors "Problems only" shows, whether the page is live, and links out to Prometheus,
Grafana, Argo CD and the Cluster Atlas), the notices for a source that doesn't answer, the
summary line and the 15 s refresh. In the background, a browser's tab shows the verdict: its
title starts with how many namespaces and components need you, or `(?)` when something is
unknown, and its icon has a shape per state (`templates/_icon.html`). When a refresh fails,
the Overview's verdict says since when it is out of date, and the tab turns unknown, until the next
answer. Colour marks what needs you: Down and Alert are the only
loud tones, and a healthy namespace's tile is green. Text has four sizes, 12px the smallest
(a drawing that shrinks to fit shrinks its own). Up to 760px wide, the
Overview's tiles are two across, the problems first in a box, and a tile's details are one part under another. The fonts, IBM Plex Sans Condensed and IBM Plex Mono (`app/static/fonts`, under
the OFL), are served by the app at `/static`, so a page asks nothing of a font CDN.

## `/api/problems`

What is wrong now, for a script or an agent (PT-226): a JSON list, empty when nothing is.
It is built from the same rows, pods, CronJobs and alerts the Overview marks, by the same
rules, so a namespace without a monitor counts too (PT-360). The Overview counts the list under its verdict from its cached read, so its count can
be one refresh behind.

```bash
curl -s http://servicemonitor.localhost:8090/api/problems
```

```json
[
  {
    "id": "3f0c9a1e5b7d2c48",
    "kind": "alert",
    "namespace": "aipostit-prod",
    "name": "KubeJobFailed",
    "application": null,
    "labels": {"alertname": "KubeJobFailed", "namespace": "aipostit-prod", "job_name": "purge-29412345", "severity": "warning"},
    "severity": "warning",
    "since": "2026-11-16T21:35:28+00:00",
    "runbook": "app-cronjob-and-job-alerts"
  }
]
```

| Field | What it is |
|---|---|
| `id` | 16 hex characters, the same on every call while the problem lasts: a hash of its kind and what it is about (an alert's labels; a target's monitor and endpoint; a namespace; a CronJob's namespace and name). |
| `kind` | `alert` (firing; Watchdog, severity `none` and what Alertmanager inhibits left out, PT-372), `target down` (a scrape target that isn't up), `replicas` (a namespace's pods: a workload short for over a minute, or with none ready), `CronJob` (late while the laptop didn't sleep, or its latest Job failed). |
| `namespace` | Where it is: an alert's `namespace` label (`null` without one); the namespace a target runs in, which can differ from its monitor's (a front-door probe's: `envoy-gateway-system`, where the front door runs; PT-361); the namespace of the pods or the CronJob. |
| `name` | An alert's name, a target's monitor, `pods` for `replicas` (the read model counts a namespace's workloads, it doesn't name them), a CronJob's name. |
| `application` | The Argo CD Application an alert is about (`<app>-<env>`): the `name` label of an `ArgoCD*` alert, which says where it is, as it has no `namespace`. `null` for every other alert (another alert's `name` label, a Certificate's or a Rollout's, isn't an Application) and for the other kinds (PT-242). |
| `labels` | A firing alert's labels as Prometheus gives them; the on-call check matches an alert's `alone_if` against them (PT-323). `null` for the other kinds. |
| `severity` | An alert's `severity` label; otherwise the Overview's tone: `critical` for Down (a target down, no pod ready, a failed Job), `warning` for Alert (pods short, a CronJob late). |
| `since` | When it started, UTC: an alert's `activeAt`; for the other kinds, which have no start time of their own, when this servicemonitor first saw it (so a restart resets it). |
| `runbook` | The anchor in the platform's `docs/RUNBOOK.md` that the alert's `runbook_url` points to (`log-alerts`); `null` for any other runbook and the other kinds. |

The list is oldest first. Every request reads its sources and waits for them, never the
cached answer a page gets (below), so a new problem is in the next answer and a resolved one
is gone from it (PT-358). The `X-Data-As-Of` header says when the oldest of them was read,
UTC. When a source it needs (the Kubernetes API, Prometheus's targets, alerts or the
replicas' and CronJobs' queries) didn't answer that read, the route answers 503 with
`{"error": "a source did not answer: alerts", "sources": {...}}` instead: an empty list
would say nothing is wrong.

## What a page waits on

A page reads the monitors first (the Kubernetes API and Prometheus's targets, at once),
then everything else it shows at once: the status's queries, the
components, on the Overview the last 24 hours and the laptop's sleeps, on the Graph tab its own
queries and its network policies. So it waits on its slowest source, not on their sum. The
Overview then reads what changed before each new problem in the background, once: an answer about the past is
kept (one that failed, or is about the last 10 minutes, is read again after a minute).

Apart from that, a page waits only on a source it has no answer for: the first load, or the load after a read
of it failed (a failure isn't kept). Otherwise it gets the source's last answer at once,
and once that is older than its lifetime, 15 s (`monitors.TTL`) for the monitors, the
status, the components, the sleeps, the Graph tab and its network policies, a minute
for the last 24 hours and the failed requests, an hour for the radar (a minute after it failed), the load also
starts one read of it in the background, which the next load sees (`app/refresh.py`). So an
open tab shows data up to a lifetime plus one read old, and nothing is read while no tab is
open. A background read is timed with `route="none"`.

Each read of an upstream source that a page waits on is timed in
`servicemonitor_upstream_seconds{route, source}` (`app/upstream.py`), next to the page's
own `http_request_duration_seconds`: `source` is `kubernetes` and `prometheus` (the
monitors and their targets), `alerts`, `slo`, `replicas`, `containers` and `cronjobs` (the
status), `alertmanager` (what it inhibits, read with `alerts`), `components`, `history`, `failed`, `radar`, `changes` (only with `route="none"`: no page waits on it), `sleeps`, `skills`, `graph` and `networkpolicies` (the
API's policies and Prometheus's pod labels, at once). A read answered from
the cache isn't counted. The slowest sources of a page, over the last hour:

```promql
histogram_quantile(0.95, sum by (source, le) (rate(servicemonitor_upstream_seconds_bucket{route="/graph"}[1h])))
```

## Release and deploy

Bump `version` in `pyproject.toml` (a PR), then Emrah tags the merge commit
`servicemonitor/vX.Y.Z` and pushes the tag: `.github/workflows/release.yml` publishes
`ghcr.io/easypeasyops/platform/servicemonitor` and puts its digest in the release's notes.
Set it as `image.digest` in `deploy/envs/ops.yaml` (a PR): Argo CD
(`apps/servicemonitor/envs/ops.yaml`) deploys what is on `main`.

## SLO burn-rate alerts

The SLO alerts' runbook link points here until the app has a runbook of its own. An alert
names the SLO (`slo` label) and the namespace; it fires when the error budget is being
spent faster than the objective allows. Start from the platform's SLO dashboard in
Grafana (traffic, errors and latency by route), then the app's logs.
