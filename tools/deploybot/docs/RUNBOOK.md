# deploybot runbook

**Not live yet (PT-417):** until `apps/deploybot/envs/ops.yaml` points here, the cluster reads
hotel_social_posts' copy of these values: change them there.

What deploybot is and why it is shaped this way: `docs/ARCHITECTURE.md`.

## Use it

The cluster's deploybot runs links' shortly (`APP=shortly`, `GITHUB_REPOSITORY=easypeasyops/links`,
PT-177). In #shortly-deploys:

- `/shortly status`: which release staging and prod run (the digests on main). Anyone.
- `/shortly release patch` (or `minor`): starts links' **Bump version**. Its PR merges once
  `ci` is green and the release goes to staging on its own, so apply a migration it needs first.
- `/shortly promote`: starts **Promote to prod**. Review and merge its PR in GitHub.
- `/shortly rollback staging` (or `prod`): starts **Roll back**. Staging's PR merges itself;
  review and merge prod's in GitHub. Again goes back one more release.

The last three are for the users in `ALLOWED_USERS` only. Each reply links to the workflow's
runs. `/shortly` alone, or anything it doesn't know, shows the help privately. Another app
(`APP`, below) gets its own command and channel.

## Settings

| Variable | What | Secret |
|---|---|---|
| `SLACK_APP_TOKEN` | app-level token `xapp-…` with `connections:write` (Socket Mode) | yes |
| `SLACK_BOT_TOKEN` | the bot token `xoxb-…` | yes |
| `GITHUB_APP_PRIVATE_KEY_BASE64` | the deploybot GitHub App's private key, base64 on one line (below) | yes |
| `GITHUB_APP_CLIENT_ID` | that App's client ID | no |
| `GITHUB_APP_INSTALLATION_ID` | its installation, which has `GITHUB_REPOSITORY` (links) among its repositories | no |
| `SLACK_TEAM_ID` | our workspace's ID (`T…`) | no |
| `SLACK_CHANNEL_ID` | #shortly-deploys' ID (`C…`) | no |
| `ALLOWED_USERS` | comma-separated Slack user IDs (`U…`) that may release, promote and roll back; empty: no one | no |
| `GITHUB_REPOSITORY` | optional, `easypeasyops/hotel_social_posts` by default: the repository whose workflows the bot starts | no |
| `APP` | optional, `aipostit` by default: the app whose releases it runs. The slash command is `/<APP>`, and `status` reads `apps/<APP>/deploy/envs/` in `GITHUB_REPOSITORY` (links' shortly: `APP=shortly`, `GITHUB_REPOSITORY=easypeasyops/links`) | no |
| `DEPLOYBOT_OFFLINE` | `1` only in CI's kind e2e: no Slack, no GitHub, Ready at once ([ARCHITECTURE](ARCHITECTURE.md)); never in the cluster | no |

All but the last three are required: the bot stops at start, naming the missing one. Secrets
never go into git: locally a `.env` (ignored), in the cluster the `deploybot` store.

## Set up once

1. **GitHub App.** In the easypeasyops organization (Settings → Developer settings → GitHub
   Apps), create **deploybot**: no webhook, repository permissions **Contents: read** and
   **Actions: read and write**, nothing else, installable only on this account. Install it on
   the repository in `GITHUB_REPOSITORY` only (links). Note its client ID and the
   installation ID (the number at the end of the installation's settings URL), and generate
   a private key. Keep it outside the repo, readable only by you, and write it into `.env`
   base64-encoded on one line (the store's loader reads one line a key), **without printing
   it**: base64 is the key itself, so never run the `base64` alone in a shared terminal or a
   chat (PT-177: a key shown that way had to be rotated):
   `printf 'GITHUB_APP_PRIVATE_KEY_BASE64=%s\n' "$(base64 -i ~/.secrets/deploybot.pem | tr -d '\n')" >> .env`.
2. **Slack app.** At api.slack.com/apps, create the app in our workspace with **Socket Mode**
   on, an app-level token with `connections:write`, the slash command `/<APP>` (`/shortly`), and the
   bot scope `commands`. Install it, then copy the bot token. Replies go through each
   command's response URL, so the bot needs no `chat:write`.
3. Put the three secrets in the `deploybot` store, and the IDs in its deploy values.

## Run it locally

```sh
cd tools/deploybot
uv sync
set -a; source .env; set +a   # the settings above
uv run python -m app.main
```

It logs `⚡️ Bolt app is running!` once connected. Each command logs who ran it.
`curl localhost:8000/readyz` answers `ok` while the Slack connection is up (503 when not).

## Release it

As every tool in this repo (`docs/DESIGN.md`, Tools in this repo): bump `version` in
`pyproject.toml` (and `uv.lock`) and merge, then, on the owner's go-ahead, tag the merge commit
`deploybot/vX.Y.Z`; `release.yml` builds, scans, signs and publishes
`ghcr.io/easypeasyops/platform/deploybot`. deploybot has no staging, so no deploy PR follows: set `image.digest` in `deploy/envs/ops.yaml` to the digest the release's notes give
(with the comment `# deploybot vX.Y.Z`) in a PR, which merges itself once `ci` is green; Argo
CD deploys it into `deploybot-ops`. A GHCR package's first release can leave it private: it
must be public, as servicemonitor's, or the pod can't pull it.

## In the cluster

The Application `deploybot-ops` (`apps/deploybot/envs/ops.yaml`) renders the
service chart with `deploy/service/values.yaml` and `deploy/envs/ops.yaml`: one
pod, no route in, egress 443 only. The IDs are in `ops.yaml`; the three secrets come from the
`deploybot` store. Load or change them from `.env`, then restart (from the repo's root):

```sh
scripts/load-app-env.sh deploybot tools/deploybot/.env
kubectl -n deploybot-ops annotate externalsecret deploybot-env force-sync=$(date +%s) --overwrite
kubectl -n deploybot-ops rollout restart deployment/deploybot
kubectl -n deploybot-ops logs deploy/deploybot   # ⚡️ Bolt app is running!
```

To add someone to the allowed users, add their Slack member ID to `allowedUsers` in
`deploy/envs/ops.yaml` (comma-separated) and merge: the pod restarts with it.

## When it doesn't answer

- Slack says "dispatch_failed" or the command times out: the bot isn't connected. Its pod is
  then not Ready (`/readyz` answers 503). Check its logs for the Socket Mode connection; a
  revoked app token fails there. A revoked bot token stops it at start, before the probes.
- The log says "OFFLINE (DEPLOYBOT_OFFLINE=1)": the pod answers no command. Only CI's kind
  e2e sets it; remove it from the values that set it and merge.
- The pod crash-loops with "GITHUB_APP_PRIVATE_KEY_BASE64 is not a whole PEM private key": the
  base64 in `.env` was cut short or mangled (it happened on the first deploy: a paste lost the
  end of the line). Rewrite the line from the key file, reload the store and restart:
  `grep -v '^GITHUB_APP_PRIVATE_KEY_BASE64=' .env > .env.new && printf 'GITHUB_APP_PRIVATE_KEY_BASE64=%s\n' "$(base64 -i ~/.secrets/deploybot.pem | tr -d '\n')" >> .env.new && mv .env.new .env`.
- "`/shortly …` failed: deploybot's log has the error": something unexpected broke; the log
  has the traceback (`kubectl -n deploybot-ops logs deploy/deploybot`).
- "I couldn't read the deploy files from GitHub" or "GitHub didn't start …": the GitHub App's
  key, client ID or installation ID is wrong, the App lost its installation, or (for a start)
  it lacks Actions: write. The log has GitHub's answer.
- "You can't run …": the person's Slack user ID isn't in `ALLOWED_USERS` (their profile →
  ⋮ → Copy member ID). Add it to `allowedUsers` in `deploy/envs/ops.yaml` and merge.
