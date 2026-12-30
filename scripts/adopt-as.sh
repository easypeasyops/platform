#!/usr/bin/env bash
# This checkout as another org would adopt it (PT-297): PLAT's "Adopt the platform" step 2 on
# the working tree, then every name of ours still left. The adopter run
# (.github/workflows/adopter-e2e.yml) runs it with a made-up org before it brings the
# platform up; nothing here touches git's history or GitHub.
#
#   scripts/adopt-as.sh <org> <repo> <prefix>
#
# It writes platform.yaml's github.org, github.repo, prefix and stagingStatus.app, the copies
# no file can read platform.yaml for (what Argo CD applies before the root renders, the
# ApplicationSet's two copies, Renovate's config) and the bootstrap check's expected.json.
# Then it lists each line that still names the old org, but for the label domain
# <org>.github.io, which an adopter keeps (PLAT, What you keep), and the paths below: exit 1
# when there is one, with a GitHub error annotation per line.
set -euo pipefail

[[ $# -eq 3 ]] || { echo "usage: $0 <org> <repo> <prefix>" >&2; exit 2; }
new_org=$1 new_repo=$2 new_prefix=$3
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
# shellcheck source=scripts/lib/platform-config.sh
source scripts/lib/platform-config.sh
old_org=$(platform_config github.org)
old_repo=$(platform_config github.repo)
[[ "$new_org" != "$old_org" ]] || { echo "adopt-as: $new_org is already platform.yaml's org" >&2; exit 2; }

# Each old/new pair as perl reads them from the environment: no quoting of the names.
swap() { # <from> <to> <file>...
  FROM=$1 TO=$2 perl -pi -e 's/\Q$ENV{FROM}\E/$ENV{TO}/g' "${@:3}"
}
swap "github.com/$old_org/$old_repo.git" "github.com/$new_org/$new_repo.git" \
  deploy/argocd/platform-bootstrap.yaml deploy/argocd/apps-root.yaml \
  deploy/argocd/platform-project.yaml deploy/argocd/apps-project.yaml \
  deploy/argocd/platform/files/applicationset.yaml apps/applicationset.yaml
swap "ghcr.io/$old_org/charts/service" "ghcr.io/$new_org/charts/service" \
  deploy/argocd/platform/files/applicationset.yaml apps/applicationset.yaml .github/renovate.json5
swap "githubusercontent.com/$old_org/$old_repo/" "githubusercontent.com/$new_org/$new_repo/" \
  .github/renovate.json5
ORG=$new_org REPO=$new_repo PREFIX=$new_prefix OLD=$old_org perl -pi -e '
  s/^(  org:\s*)\S+/$1$ENV{ORG}/; s/^(  repo:\s*)\S+/$1$ENV{REPO}/; s/^(prefix:\s*)\S+/$1$ENV{PREFIX}/;
  s/^(  app:\s*)\Q$ENV{OLD}\E-/$1$ENV{ORG}-/' platform.yaml
uv run --quiet --script scripts/gen_bootstrap_expected.py
echo "adopt-as: platform.yaml and its copies now name $new_org/$new_repo, prefix $new_prefix"

# What may still name the old org, each for a reason:
#   *.md, docs/        what the docs and the changelog quote (an adopter rewrites them by hand)
#   tests and fixtures tests/, tools/*/tests/, charts/*/tests/: data, not configuration
#   apps/              app data, which new-app.py writes for the adopter's own apps
#   tools/servicemonitor/, tools/deploybot/  apps, deployed from apps/ like any other
#   expiries.yaml      the owner's record of their own secrets
#   deploy/kind/provenance-canary.yaml  a release of one of our apps, which an adopter
#                      replaces with one of theirs once they have one (DESIGN)
#   charts/service/Chart.yaml's line on where the chart was copied from: history
allowed=(':!*.md' ':!docs/' ':!tests/' ':(exclude,glob)tools/*/tests/**'
  ':(exclude,glob)charts/*/tests/**' ':!apps/' ':!tools/servicemonitor/' ':!tools/deploybot/'
  ':!expiries.yaml' ':!deploy/kind/provenance-canary.yaml')
left=$(git grep -n -I -F "$old_org" -- . "${allowed[@]}" \
  | OLD=$old_org perl -ne '
      ($loc, $text) = /^([^:]+:\d+):(.*)$/ or next;
      $text =~ s/\Q$ENV{OLD}\E(\\?\.github\\?\.io)//g;  # the label domain, kept
      $text =~ s/# Copied from \Q$ENV{OLD}\E\///;        # where the chart came from
      print "$loc:$text\n" if $text =~ /(?<![\w-])\Q$ENV{OLD}\E(?![\w-])/' || true)
if [[ -n "$left" ]]; then
  echo "adopt-as: $(wc -l <<<"$left" | tr -d ' ') lines still name $old_org after adopting as $new_org:" >&2
  while IFS=: read -r file line text; do
    echo "::error file=$file,line=$line::still names $old_org after adopting as $new_org: read it from platform.yaml (or the chart's org/repoURL)"
    echo "  $file:$line:$text" >&2
  done <<<"$left"
  exit 1
fi
echo "adopt-as: no name of $old_org left outside the allowed paths"
