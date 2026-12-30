# This repo's part of /platform-howto

`/platform-howto` is generic; this file holds what only this platform knows. The skill
loads it after `platform.yaml`, so `<space>` and `<context>` mean the same here.

## The apps and guides

The apps are the folders in `apps/`; an env file's `repoURL` names the app's repo where it
has its own. The guides
include Add a secret, Add a database, Add an SLO and its alerts, Add a CronJob, Send an
app's alerts to Slack, Ship a release as a canary and Remove an app.

## Guides a dedicated skill owns

| Guide | Skill |
| --- | --- |
| My pod was refused | `/platform-pod-refused` |
| Find everything one request logged | `/platform-request-trace` |
| Roll back a release | `/platform-rollback` |
| Move the app's platform.lock | `/platform-lock-move` |

## Platform-side steps

- A secret store for an app is `deploy/secrets/app-stores.yaml`: a PR here.
- Loading a secret's value is `scripts/load-app-env.sh`, the owner's to run: give them the
  command with the key names.
- One cluster-loading step at a time (`CLAUDE.md`, The laptop cluster has no spare memory).
