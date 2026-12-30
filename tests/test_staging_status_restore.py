"""scripts/cluster.sh puts the staging-status App's key back into a new cluster's store
(PT-402): `create` runs scripts/load-staging-status-key.sh where Keychain has the key and the
store lacks it, and `install` ends by saying the poster is off where the store still has none.

The real `create`, `install` and `platform` are cut out of cluster.sh (see test_root_params.py);
whatever else they call does nothing. `security`, `kubectl` and `kind` are stubs, so neither the
Keychain nor a cluster is ever reached: the harness stops before anything where they aren't.
"""

import base64
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_app_env_keychain import SECURITY
from tests.test_root_params import _function
from tests.test_staging_status_key import BODY, PEM, SERVICE, _keychain, _log

ROOT = Path(__file__).resolve().parent.parent
CLUSTER_SH = ROOT / "scripts/cluster.sh"
OTHER = PEM.replace(BODY[0].encode(), BODY[0][::-1].encode())
OFF = "staging status poster: off"
CONTEXT = "kind-shortly"

# The store is the file stored.pem: what `apply` got, and what the lookup answers from.
KUBECTL = r"""#!/bin/bash
echo "$*" >>"$STUBS/kubectl.args"
case " $* " in
  *" get secret staging-status "*)
    [[ -z ${LOOKUP_FAILS:-} ]] || { echo "Unable to connect to the server" >&2; exit 1; }
    if [[ -f $STUBS/stored.pem ]]; then echo found; fi ;;
  *" --from-file=private-key=/dev/stdin "*) cat >"$STUBS/created.pem"; echo "kind: Secret" ;;
  *" apply "*)
    cat >/dev/null
    if [[ -f $STUBS/created.pem ]]; then mv "$STUBS/created.pem" "$STUBS/stored.pem"; fi ;;
  *"platform-bootstrap.yaml "*) echo '{"spec":{"source":{"helm":{}}}}' ;;
  *" get applications -l "*) echo application.argoproj.io/child ;;
  *" config current-context "*) echo kind-shortly ;;
esac
"""

# The functions under test, and those of PT-402 once cluster.sh has them (any `staging_*`).
REAL = ("on", "bool", "apps_in_chart", "up", "create", "install", "platform")


def _harness(command: str, cluster: str) -> str:
    text = CLUSTER_SH.read_text()
    names = re.findall(r"^(\w+)\(\) \{", text, re.MULTILINE)
    real = [n for n in names if n in REAL or n.startswith("staging_")]
    library = [
        "bucket_up",
        "admin_logins",
        "bucket_restore_databases",
        "app_envs_to_store",
        "slack_token_to_store",
        "grafana_viewer_in_store",
        "backup_copy_in_store",
        "github_login_in_store",
        "grafana_github_in_store",
    ]
    return "\n".join(
        [
            "set -euo pipefail",
            # Before anything else: never the real Keychain or a real cluster.
            "for c in security kubectl kind; do",
            '  [[ $(command -v $c) == "$STUBS/$c" ]] || exit 97',
            "done",
            f"ROOT={ROOT} CLUSTER={cluster} APPS_ROOT={ROOT}/deploy/argocd",
            "GITHUB_ORG=org PLATFORM_REPO_URL=https://github.com/org/platform.git",
            'source "$ROOT/scripts/lib/platform.sh"',
            *[f"{n}() {{ :; }}" for n in [*library, *names] if n not in real],
            'slack_token_in_store() { echo "${SLACK_TOKEN:-}"; }',
            "slack_token_missing() { echo SLACK-TOKEN-MISSING; }",
            "apply_retry() { if [[ \" $* \" == *' -f - '* ]]; then cat >/dev/null; fi; }",
            'root_params() { echo "$*" >>"$STUBS/root_params.args"; '
            'echo \'[{"name":"arch","value":"amd64"}]\'; }',
            # The script's own initial values: under `set -u` a missing one must show.
            *re.findall(r"^(?:SLACK_MISSING|STAGING_OFF)=.*$", text, re.MULTILINE),
            *[_function(text, n) for n in real],
            command,
        ]
    )


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    (tmp_path / "keychain").mkdir()
    kind = '#!/bin/bash\necho "$*" >>"$STUBS/kind.args"\necho shortly\necho other\n'
    for name, body in [("security", SECURITY), ("kubectl", KUBECTL), ("kind", kind)]:
        stub = tmp_path / name
        stub.write_text(body)
        stub.chmod(0o755)
    return tmp_path


def _run(
    stubs: Path, command: str, cluster: str = "shortly", **env: str
) -> subprocess.CompletedProcess[str]:
    """`command` in cluster.sh's functions; no piece of the key may show, whatever happens."""
    done = subprocess.run(
        ["/bin/bash", "-c", _harness(command, cluster)],
        env={
            "PATH": f"{stubs}:/usr/bin:/bin",
            "STUBS": str(stubs),
            "USER": "me",
            "KUBECONFIG": str(stubs / "no-kubeconfig"),
            "CONTEXT": f"kind-{cluster}",
            "SLACK": "0",
            "ARGOCD_APPS": "0",
            **env,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 97, "a stub isn't first on PATH"
    logs = [_log(stubs, f"{n}.args") for n in ("security", "kubectl", "kind", "root_params")]
    encoded = base64.b64encode(PEM).decode()
    for secret in (BODY[0][:16], BODY[-1][:16], encoded[:16], encoded[4000:4016]):
        for shown in [done.stdout, done.stderr, *logs]:
            assert secret not in shown
    return done


def _stored(stubs: Path) -> bytes | None:
    path = stubs / "stored.pem"
    return path.read_bytes() if path.exists() else None


def _loads(stubs: Path) -> list[str]:
    """kubectl calls that write the staging-status Secret."""
    calls = _log(stubs, "kubectl.args").splitlines()
    return [c for c in calls if " create secret generic staging-status " in c or " apply " in c]


def _off_lines(done: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in done.stdout.splitlines() if line.startswith(OFF)]


def _staging_param(stubs: Path) -> str:
    """root_params' third argument, as platform() last passed it."""
    return _log(stubs, "root_params.args").splitlines()[-1].split()[2]


# `other`: the loader's own default is kind-shortly, so only another name shows that create
# passes it the context.
@pytest.mark.parametrize("cluster", ["shortly", "other"])
def test_create_loads_the_key_from_keychain_and_the_poster_comes_on(
    stubs: Path, cluster: str
) -> None:
    _keychain(stubs, PEM)
    created = _run(stubs, "create", cluster)
    assert created.returncode == 0, created.stderr
    assert _stored(stubs) == PEM
    writes = _loads(stubs)
    assert len(writes) == 2
    for call in writes:
        assert f"--context kind-{cluster}" in call

    installed = _run(stubs, "install", cluster)
    assert installed.returncode == 0, installed.stderr
    assert _staging_param(stubs) == "true"
    assert _off_lines(installed) == []


def test_a_store_that_has_the_key_is_left_alone(stubs: Path) -> None:
    _keychain(stubs, PEM)
    (stubs / "stored.pem").write_bytes(OTHER)
    done = _run(stubs, "up")
    assert done.returncode == 0, done.stderr
    assert _loads(stubs) == []
    assert _stored(stubs) == OTHER
    reads = _log(stubs, "security.args").splitlines()
    assert not [c for c in reads if SERVICE in c and " -w" in c]
    assert _staging_param(stubs) == "true"
    assert _off_lines(done) == []


@pytest.mark.parametrize(
    ("env", "off", "code"),
    [
        ({}, 1, 0),
        ({"SLACK": "1"}, 1, 1),
        ({"MONITORING": "0"}, 0, 0),
    ],
    ids=["off", "off-and-slack-missing", "no-monitoring"],
)
def test_install_says_the_poster_is_off_where_neither_has_the_key(
    stubs: Path, env: dict[str, str], off: int, code: int
) -> None:
    created = _run(stubs, "create", **env)
    assert created.returncode == 0, created.stderr
    assert "WARNING" not in created.stderr
    assert _loads(stubs) == []

    done = _run(stubs, "install", **env)
    assert done.returncode == code, done.stderr
    assert "platform ready" in done.stdout, done.stderr
    assert _staging_param(stubs) == "false"
    lines = _off_lines(done)
    assert len(lines) == off, done.stdout
    for line in lines:
        assert "scripts/load-staging-status-key.sh" in line
        assert done.stdout.index("platform ready") < done.stdout.index(line)
    if code:
        assert "SLACK-TOKEN-MISSING" in done.stdout
        assert done.stdout.index(OFF) < done.stdout.index("SLACK-TOKEN-MISSING")


def test_a_keychain_item_that_is_no_key_only_warns(stubs: Path) -> None:
    _keychain(stubs, b"not a key\n")
    done = _run(stubs, "create")
    assert done.returncode == 0, done.stderr
    assert _stored(stubs) is None
    assert _loads(stubs) == []
    assert "WARNING" in done.stderr


def test_a_failed_lookup_fails_create_and_loads_nothing(stubs: Path) -> None:
    """Read as "no key", it would write Keychain's key over whatever the store holds."""
    _keychain(stubs, PEM)
    done = _run(stubs, "create", LOOKUP_FAILS="1")
    assert done.returncode != 0, done.stdout
    assert f"--context {CONTEXT} -n secret-store get secret staging-status" in _log(
        stubs, "kubectl.args"
    )
    assert _loads(stubs) == []
    assert _stored(stubs) is None
