# shellcheck shell=bash
# A value of platform.yaml (PT-274, PT-279) for shell scripts, without yq: it is optional on
# the laptop (scripts/cluster.sh runs without it), and verify-image.sh, the deploy gate, must
# not need it. platform.yaml is two levels of `key: value`; tests/test_platform_config.py
# checks this reads every value as YAML does.
#
#   . scripts/lib/platform-config.sh; org=$(platform_config github.org)
platform_config() {
  local file
  file="$(dirname "${BASH_SOURCE[0]}")/../../platform.yaml"
  awk -v section="${1%%.*}" -v key="${1#*.}" '
    /^[^ #]/ { inside = ($0 ~ "^" section ":") }
    inside && $1 == key ":" { sub(/^ *[^:]+: */, ""); sub(/ +#.*$/, ""); print; found = 1; exit }
    END { exit !found }
  ' "$file" || { echo "platform.yaml has no $1" >&2; return 1; }
}
