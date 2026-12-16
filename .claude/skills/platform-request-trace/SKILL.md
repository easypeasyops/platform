---
name: platform-request-trace
scope: platform
stage: run
description: Gather everything one request logged, read only, from its request_id (the X-Request-ID the front door gives it), or find that ID first from an app, a time and a status. Queries VictoriaLogs for the front door's access line and every app line, and returns them in time order with where each came from. Use when the owner says "trace this request", "what happened to request 6fccddce-...", "a user got a 500 on shortly staging at 14:05, find it", "why was this call slow" or "find the request_id for that error".
---

# Trace one request

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<space>` is `atlassian.space`, `<context>` is `cluster.context`.

The how is the `<space>` page "Find everything one request logged"
(find it by title: `searchConfluence` with `space = "<space>" AND type = page AND title = "Find everything one request logged"`, cloudId `atlassian.cloudId`),
and the store is `docs/RUNBOOK.md`, "Logs" and "The access log". Read them from `main`;
don't copy them here.

Arguments: a `request_id`, or `<app>-<env>` with a time (default: the last 15 minutes) and
a status or path to find one. Read only: a port-forward to the log store and queries, nothing
else. A request's lines are kept 30 days at most (less if the store outgrew its disk).

A time the owner gives is in `owner.timezone`; the store's `_time` is UTC. Query an absolute
range with the offset, as in `_time:[2026-12-16T14:00:00-08:00, 2026-12-16T14:10:00-08:00]`,
and report times in their zone.

## 1. Reach the store

Each query below runs in one shell command with the port-forward, which it stops after:

```bash
kubectl --context <context> -n monitoring port-forward svc/victoria-logs 19428:9428 >/dev/null 2>&1 & pf=$!; sleep 3
q() { curl -s -m 15 localhost:19428/select/logsql/query --data-urlencode "query=${1}"; }
q '<query>'
kill $pf
```

Nothing comes back at all: the store is down (RUNBOOK, Logs).

## 2. Find the request_id (when you don't have it)

- From a response: `curl -sD - -o /dev/null <url> | grep -i x-request-id`.
- From the front door, by the app's hostname (`apps/front-door-probes.yaml`, or the app's
  route). `authority` keeps the port the client typed, so match it with `~`:

```bash
q '_time:15m {kubernetes.pod_namespace="envoy-gateway-system", kubernetes.container_name="envoy"} authority:~"staging.sho.rt" response_code:=500 | fields _time, authority, path, request_id, response_code, response_flags | sort by (_time desc) | limit 10'
```

- From the app, by its namespace: `q '_time:15m {kubernetes.pod_namespace="<app>-<env>"} status:=500 | fields _time, request_id, route, _msg'`.

One request or many? Count before picking one: the door query with
`| stats by (response_code, response_flags) count() requests` in place of its `fields`.
Many failing the same way is an incident on the app, not one request: say so first, with
the count and since when; a deploy just before it points at `/platform-rollback`. Once it
is fixed, the proof is the same count at zero over the last 5 minutes and
`scripts/alerts-firing.sh <app>-<env>` showing none of the incident's alerts; quote both.

Several match: list them (time, path, status) and ask which, unless one fits what the owner
said.

## 3. Every line it left

No stream filter, so every namespace is searched. Widen `_time` to the request's age (up to
`30d`).

```bash
q '_time:1d request_id:="<id>" | fields _time, kubernetes.pod_namespace, kubernetes.container_name, _msg, level, status, response_code, response_flags, route, trace_id | sort by (_time)'
```

Read it:

- **A door line and the app's:** the request reached the app. An `error` line, or a status
  of 500 or more, is where it failed. A gap between the door's time and the app's last
  line is where it was slow.
- **A door line alone:** it stopped at the door (no route, upstream down, timeout): its
  `response_flags` say which (RUNBOOK, The access log).
- **No door line:** the request never came through the front door (a probe from inside,
  another app), or it is older than the store keeps.
- **App lines without the ID:** the app doesn't log `request_id` (made before app-template
  #17, #19, #20; the guide's "Make your app log it"), or the work ran outside the request
  (a Celery task). Say so: that's the app's fix, in its repo.

## 4. Its trace, when one exists

An app line with a `trace_id` (shortly's, where it sends spans) is the request's trace. A
trace exists only where Tempo runs, which is a kind e2e or a cloud run while its job lasts,
never the laptop (RUNBOOK, Traces). There, the trace shows where the time went:

```bash
kubectl --context <the run's context> -n traces port-forward service/tempo 13200:3200 >/dev/null 2>&1 & pf=$!; sleep 3
curl -s -m 15 localhost:13200/api/v2/traces/<trace_id> | jq '[.trace.resourceSpans[] | .resource.attributes as $r | .scopeSpans[].spans[] | {service: ($r[] | select(.key == "service.name") | .value.stringValue), name, ms: ((.endTimeUnixNano | tonumber) - (.startTimeUnixNano | tonumber)) / 1e6}]'
kill $pf
q '_time:1d trace_id:="<trace_id>" | fields _time, kubernetes.pod_namespace, _msg, level | sort by (_time)'
```

The second query finds the trace's lines that carry no `request_id`, such as work the request
started in another app. In Grafana the same jump is a click (RUNBOOK, Follow one request).
No `trace_id` on the lines, or no Tempo: skip this step and say so.

## 5. Report

A table in time order: time, where (namespace / container), the line (`_msg`), level and
status. With a trace, add its slowest spans (service, name, ms). Then one line: what
happened to the request and where. Name what you couldn't see (lines past retention, an app
that doesn't log the ID, no trace). A line holding a token, cookie, password or
`Authorization` value is quoted with `<redacted>` in its place.
