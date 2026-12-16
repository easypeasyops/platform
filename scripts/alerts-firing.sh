#!/usr/bin/env bash
# Which alerts are firing now? Reads Alertmanager through the API server proxy, read only
# (no port-forward, no silence, no ack):
#
#   scripts/alerts-firing.sh [<namespace>]
#
# Prints each active, unsilenced alert's name, namespace, severity and since when (UTC, and
# how long ago), oldest first; with <namespace>, only that namespace's. Watchdog always fires
# and has no namespace: seeing it means Alertmanager answered. The incident skills run it to
# prove a fix (PT-313). KUBE_CONTEXT picks the cluster (default kind-shortly).
set -euo pipefail

ns="${1:-}"
k=(kubectl --context "${KUBE_CONTEXT:-kind-shortly}")
url='/api/v1/namespaces/monitoring/services/http:kps-alertmanager:9093/proxy/api/v2/alerts?active=true&silenced=false'

rows=$("${k[@]}" get --raw "$url" | jq -r --arg ns "$ns" '
  def ago: (now - .) as $s | if $s < 3600 then "\($s / 60 | floor)m"
    elif $s < 86400 then "\($s / 3600 | floor)h\($s % 3600 / 60 | floor)m"
    else "\($s / 86400 | floor)d\($s % 86400 / 3600 | floor)h" end;
  [.[] | select($ns == "" or .labels.namespace == $ns)] | sort_by(.startsAt)[]
  | (.startsAt | sub("\\.[0-9]+"; "") | fromdateiso8601) as $t
  | [.labels.alertname, (.labels.namespace // "-"), (.labels.severity // "-"),
     "\($t | todate) (\($t | ago) ago)"] | @tsv')

if [[ -z "$rows" ]]; then
  echo "no alerts firing${ns:+ in $ns}"
  exit 0
fi
{ printf 'ALERT\tNAMESPACE\tSEVERITY\tSINCE\n'; printf '%s\n' "$rows"; } | column -t -s $'\t'
