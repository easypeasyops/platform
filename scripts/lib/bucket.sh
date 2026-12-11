# shellcheck shell=bash
# kind's backup bucket outside the cluster (PT-45): SeaweedFS serving S3 from a container
# beside the kind node, on the kind network, with its data on a named volume. `cluster.sh
# down` deletes the cluster, not the volume, so a new cluster finds every backup, as a cloud
# bucket outlives the cluster it backs up. Sourced by scripts/cluster.sh (create starts it,
# down stops it); the names live here so the Service that points at it agrees.
#
# The bucket's one S3 identity lives with the data, in the volume (identity/): the cluster
# that comes and goes reads it from there, never the other way round. `create` seeds it once,
# from the cluster's store where one already has keys (so a running cluster keeps its
# databases' keys), else new; then copies it into the store's Secret seaweedfs-s3, which the
# databases' and the restore drills' keys come from (the backup-bucket store). The keys pass
# through pipes, never arguments, and are never printed.
BUCKET_CONTAINER=$CLUSTER-backups # also its name on the kind network, which pods resolve
BUCKET_VOLUME=$CLUSTER-backups
BUCKET_STORE_SECRET=seaweedfs-s3 # in namespace secret-store
# 4.48, pinned by digest (the tag is what it is, the digest that it can't change). SeaweedFS
# rather than MinIO: MinIO's community images stopped in Oct 2025 and its repository is
# archived; SeaweedFS (Apache-2.0) serves S3 from one process. Its /data belongs to uid
# 1000, and a new named volume takes that owner.
BUCKET_IMAGE=docker.io/chrislusf/seaweedfs@sha256:4e61d15fd35994cb1e43e1e553dff106794841fd9a99ade2fc8c8bfce4d7872d

# Run a shell in the volume, as the bucket's user, with stdin passed through.
bucket_sh() {
  docker run --rm -i --user 1000:1000 --network none -v "$BUCKET_VOLUME:/data" \
    --entrypoint sh "$BUCKET_IMAGE" -c "$1"
}

# "<access-key> <secret-key>" from the store of kube context $1, or nothing.
bucket_store_keys() {
  kubectl --context "$1" -n secret-store get secret "$BUCKET_STORE_SECRET" --ignore-not-found \
    -o go-template='{{with .data}}{{index . "access-key" | base64decode}} {{index . "secret-key" | base64decode}}{{end}}'
}

# Start the bucket for the cluster of kube context $1, or leave it running when it runs this
# image; then make sure the store has its keys.
bucket_up() {
  local context=$1 keys stored from a s
  docker volume create "$BUCKET_VOLUME" >/dev/null
  if ! bucket_sh 'test -s /data/identity/keys'; then
    keys=$(bucket_store_keys "$context") from="the store's"
    if [[ -z "$keys" ]]; then
      keys=$(python3 -c 'import secrets, string
a = string.ascii_letters + string.digits
print(*("".join(secrets.choice(a) for _ in range(40)) for _ in range(2)))')
      from=new
    fi
    # keys: "<access> <secret>"; s3.json: the one identity backups use.
    # shellcheck disable=SC2016 # expanded by the container's shell
    printf '%s\n' "$keys" | bucket_sh 'set -e; umask 077; mkdir -p /data/identity
      read -r a s; printf "%s %s\n" "$a" "$s" >/data/identity/keys
      printf "{\"identities\":[{\"name\":\"backup\",\"credentials\":[{\"accessKey\":\"%s\",\"secretKey\":\"%s\"}],\"actions\":[\"Admin\",\"Read\",\"Write\",\"List\",\"Tagging\"]}]}" \
        "$a" "$s" >/data/identity/s3.json'
    echo "backups: volume $BUCKET_VOLUME holds the bucket's S3 identity ($from keys)"
  fi
  if [[ "$(docker inspect -f '{{.Config.Image}} {{.State.Running}}' "$BUCKET_CONTAINER" 2>/dev/null)" \
    != "$BUCKET_IMAGE true" ]]; then
    docker rm -f "$BUCKET_CONTAINER" >/dev/null 2>&1 || true
    # Not published on the laptop: only the cluster's pods reach it, by its name
    # (deploy/kind/backups.yaml). Master, volume, filer and S3 gateway in one process; small
    # volumes (64 MB), as many as the disk allows.
    docker run -d --name "$BUCKET_CONTAINER" --restart unless-stopped --network kind \
      --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges \
      --memory 512m --log-opt max-size=10m --log-opt max-file=2 \
      -v "$BUCKET_VOLUME:/data" --entrypoint /usr/bin/weed "$BUCKET_IMAGE" \
      server -dir=/data -ip.bind=0.0.0.0 -master.volumeSizeLimitMB=64 -volume.max=0 \
      -s3 -s3.port=8333 -s3.config=/data/identity/s3.json >/dev/null
  fi
  keys=$(bucket_sh 'cat /data/identity/keys')
  stored=$(bucket_store_keys "$context")
  if [[ -z "$stored" ]]; then
    # Argo CD creates the namespace later (the secret-store Application); same label as its
    # managedNamespaceMetadata, as slack_token_to_store does.
    kubectl --context "$context" create namespace secret-store --dry-run=client -o yaml \
      | kubectl --context "$context" label --local -f - -o yaml \
        pod-security.kubernetes.io/enforce=restricted \
      | kubectl --context "$context" apply --server-side --field-manager=backup-bucket -f - >/dev/null
    read -r a s <<<"$keys"
    printf '%s' "$a" | kubectl --context "$context" -n secret-store create secret generic \
      "$BUCKET_STORE_SECRET" --from-file=access-key=/dev/stdin --dry-run=client -o json \
      | S="$s" jq '.data["secret-key"] = (env.S | @base64)' \
      | kubectl --context "$context" apply --server-side --field-manager=backup-bucket -f - >/dev/null
    echo "backups: S3 identity copied from volume $BUCKET_VOLUME into secret-store/$BUCKET_STORE_SECRET"
  elif [[ "$stored" != "$keys" ]]; then
    echo "FAIL: secret-store/$BUCKET_STORE_SECRET holds other keys than the bucket's (volume" >&2
    echo "      $BUCKET_VOLUME), so the databases couldn't write to it" >&2
    return 1
  fi
  echo "backups: SeaweedFS ($BUCKET_CONTAINER) serves S3 at http://$BUCKET_CONTAINER:8333, data in volume $BUCKET_VOLUME"
}

# Stop the bucket. The volume, and every backup in it, stays unless $1 is --purge-backups.
bucket_down() {
  docker rm -f "$BUCKET_CONTAINER" >/dev/null 2>&1 || true
  if ! docker volume inspect "$BUCKET_VOLUME" >/dev/null 2>&1; then return 0; fi
  if [[ "${1:-}" == --purge-backups ]]; then
    docker volume rm "$BUCKET_VOLUME" >/dev/null
    echo "backups: deleted volume $BUCKET_VOLUME, every backup in it, and the bucket's keys"
  else
    echo "backups: kept in volume $BUCKET_VOLUME; the next \`up\` serves them again."
    echo "  To delete them: scripts/cluster.sh down --purge-backups"
  fi
}

# A command in the bucket's own shell (weed shell), its output on stdout.
bucket_weed() { docker exec "$BUCKET_CONTAINER" sh -c "echo '$1' | weed shell" 2>/dev/null; }

# Whether cnpg-backups/$1 (<ns>/<release>-db) holds a base backup: 0 yes, 1 no (a new
# database), 2 the bucket didn't say. weed shell prints nothing and exits 0 both for a path
# that isn't there and for a call that failed, so "no" needs a listing that answered: the
# folder's parent named in a listing of the level above it, which is never empty here (the
# caller returns early on an empty bucket). A folder that is there but shows no base backup
# is 2, after a few tries: starting such a database empty is what lost prod's rows on
# 2026-12-10 (a call that failed right after another fs.mv), and one that holds only WAL
# couldn't archive anyway ("Expected empty archive").
bucket_has_backup() {
  local ns=${1%%/*} db=${1#*/} listing _
  listing=$(bucket_weed "fs.ls /buckets/cnpg-backups")
  [ -n "$listing" ] || return 2
  grep -qxF "$ns" <<<"$listing" || return 1
  listing=$(bucket_weed "fs.ls /buckets/cnpg-backups/$ns")
  [ -n "$listing" ] || return 2
  grep -qxF "$db" <<<"$listing" || return 1
  # Read whole, then searched: a `| grep -q` under pipefail can fail on a listing that has
  # one, if grep exits before weed shell has written the rest.
  for _ in 1 2 3; do
    listing=$(bucket_weed "fs.ls /buckets/cnpg-backups/$1/base")
    grep -qE '^[0-9]{8}T[0-9]{6}$' <<<"$listing" && return 0
    sleep 2
  done
  return 2
}

# Where an `up` that died between moving cnpg-backups/$1 (<ns>/<release>-db) aside and
# restoring it left its backups (PT-205): the newest <ns>-rebuilt-<stamp>/<release>-db with a
# base backup, printed, when $1 is empty (the move leaves <ns> with nothing, or <release>-db
# with nothing), so nothing archived there since. Else 1: a folder with WAL in it, or an
# empty listing that may be a failed call, stays bucket_has_backup's "can't tell".
bucket_stranded_backup() {
  local ns=${1%%/*} db=${1#*/} top listing dir _
  top=$(bucket_weed "fs.ls /buckets/cnpg-backups")
  grep -qxF "$ns" <<<"$top" || return 1
  for _ in 1 2 3; do
    listing=$(bucket_weed "fs.ls /buckets/cnpg-backups/$ns")
    if grep -qxF "$db" <<<"$listing"; then
      listing=$(bucket_weed "fs.ls /buckets/cnpg-backups/$ns/$db")
    fi
    [ -z "$listing" ] || return 1
    sleep 2
  done
  while read -r dir; do
    listing=$(bucket_weed "fs.ls /buckets/cnpg-backups/$dir/$db/base")
    if grep -qE '^[0-9]{8}T[0-9]{6}$' <<<"$listing"; then
      echo "$dir/$db"
      return 0
    fi
  done < <(grep -E "^$ns-rebuilt-[0-9]{12}\$" <<<"$top" | sort -r)
  return 1
}

# Bring a rebuilt cluster's databases back from the bucket (PT-186), before the apps'
# Applications exist. For each app database the env files $@ render with backups on
# (scripts/rebuilt-databases.py) that has no Cluster here yet, and whose folder
# cnpg-backups/<ns>/<release>-db holds a base backup: move the folder aside to
# <ns>-rebuilt-<stamp>/<release>-db (RUNBOOK, A lost database), so the new Cluster's own
# folder is empty and it archives; then create the namespace, the keys and the ObjectStore,
# and the Cluster bootstrapped by `recovery` from the moved folder. Once it is healthy, its
# bootstrap goes back to the chart's (initdb), which the operator reads only when it creates
# a Cluster: Argo CD's server-side diff would otherwise send both bootstraps to the
# operator's webhook, which refuses them, and never sync the app (2026-12-10). Then Argo CD
# adopts them as the chart renders them. A database with no backup (a
# fresh bucket, a new app) is left to Argo CD: initdb, as before. One that has a Cluster
# already is never touched, so `up` on a running cluster changes nothing.
bucket_restore_databases() {
  local renders stamp line ns db folder moved stranded secret phase restored=() r
  return 0 # PT-206 demo, do not merge: the restore broken on purpose
  docker inspect "$BUCKET_CONTAINER" >/dev/null 2>&1 || return 0 # not kind's bucket
  # A fresh bucket (CI's kind e2e, a first `up`) holds nothing to restore: no renders.
  bucket_weed "fs.ls /buckets/cnpg-backups" | grep -q . || return 0
  renders=$(mktemp -d)
  # What Argo CD will render, with the apps' values from their repos. A failure elsewhere
  # in its checks still leaves the renders of every app that rendered.
  uv run --script "$ROOT/scripts/check-apps.py" --out "$renders" >/dev/null 2>&1 \
    || echo "databases: check-apps.py reported errors; only the apps that rendered are restored" >&2
  stamp=$(date -u +%Y%m%d%H%M)
  while read -r line; do
    IFS=$'\t' read -r ns db folder moved secret \
      < <(jq -r '[.namespace, .cluster, .folder, .moved, .secret] | @tsv' <<<"$line")
    if kubectl -n "$ns" get cluster "$db" >/dev/null 2>&1; then continue; fi
    bucket_has_backup "$folder" && r=0 || r=$?
    if [ "$r" = 1 ]; then
      echo "databases: $ns/$db has no backup in cnpg-backups/$folder: a new database"
      continue
    elif [ "$r" = 2 ] && stranded=$(bucket_stranded_backup "$folder"); then
      # An earlier `up` moved them aside and died: restore from where they are.
      line=$(jq -c --arg from "${moved%/*}" --arg to "${stranded%/*}" \
        'walk(if type == "string" then split($from) | join($to) else . end)' <<<"$line")
      echo "databases: $ns/$db's backups are in cnpg-backups/$stranded, where an interrupted up moved them"
    elif [ "$r" = 2 ]; then
      echo "FAIL: couldn't tell whether cnpg-backups/$folder holds a base backup: not starting $ns/$db empty." >&2
      echo "  Check it: docker exec $BUCKET_CONTAINER sh -c 'echo \"fs.ls /buckets/cnpg-backups/$folder/base\" | weed shell'; then run up again" >&2
      return 1
    else
      bucket_weed "fs.mv /buckets/cnpg-backups/$folder /buckets/cnpg-backups/$moved" >/dev/null
      echo "databases: $ns/$db's backups moved aside to cnpg-backups/$moved"
      if bucket_weed "fs.ls /buckets/cnpg-backups/$folder/base" | grep -qE '^[0-9]{8}T[0-9]{6}$'; then
        echo "FAIL: couldn't move cnpg-backups/$folder aside to $moved" >&2
        return 1
      fi
    fi
    jq '{apiVersion: "v1", kind: "List", items: .before}' <<<"$line" \
      | kubectl apply --server-side --field-manager=cluster-sh -f - >/dev/null
    # The keys before the Cluster: its recovery reads the moved folder with them. Created
    # even without them: once it exists, a later `up` leaves it to the RUNBOOK instead of
    # letting Argo CD start it empty.
    for _ in $(seq 1 60); do
      kubectl -n "$ns" get secret "$secret" >/dev/null 2>&1 && break
      sleep 2
    done
    kubectl -n "$ns" get secret "$secret" >/dev/null 2>&1 \
      || echo "databases: WARN: no Secret $ns/$secret after 2 minutes; its recovery may fail" >&2
    jq '.manifest' <<<"$line" | kubectl create -f - >/dev/null
    echo "databases: $ns/$db restores from them"
    restored+=("$ns $db $(jq -c '[{op: "replace", path: "/spec/bootstrap", value: .bootstrap},
      {op: "remove", path: "/spec/externalClusters"}]' <<<"$line")")
  done < <(uv run --script "$ROOT/scripts/rebuilt-databases.py" "$renders" "$stamp" "$@")
  rm -rf "$renders"
  # All restore at once; then each, once healthy, gets the chart's bootstrap back.
  for r in ${restored[@]+"${restored[@]}"}; do
    read -r ns db patch <<<"$r"
    for _ in $(seq 1 150); do
      phase=$(kubectl -n "$ns" get cluster "$db" -o jsonpath='{.status.phase}')
      [[ $phase == "Cluster in healthy state" ]] && break
      sleep 2
    done
    if [[ $phase != "Cluster in healthy state" ]]; then
      echo "FAIL: $ns/$db not healthy after 5 minutes ('$phase'): RUNBOOK, A rebuilt cluster's databases" >&2
      return 1
    fi
    kubectl -n "$ns" patch cluster "$db" --type=json -p "$patch" >/dev/null
    kubectl -n "$ns" delete objectstore "$db-rebuilt" --ignore-not-found >/dev/null
    echo "databases: $ns/$db restored; Argo CD adopts it"
  done
}
