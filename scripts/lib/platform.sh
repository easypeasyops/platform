# shellcheck shell=bash
# platform.yaml's prefix (PT-278), and the Mac's local names built from it: the Keychain
# services in scripts/lib/{slack,admin-logins,app-env}.sh, launchd labels, state, share and
# log folders, and the Slack bot. The Python scripts read the same key. Found from this file's
# own path, so a script that sources it needs no ROOT.
# shellcheck disable=SC2034 # read by the scripts that source this
PLATFORM_PREFIX=$(sed -n 's/^prefix: *\([^ #]*\).*/\1/p' "$(dirname "${BASH_SOURCE[0]}")/../../platform.yaml")
