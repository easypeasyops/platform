"""An app's keys survive a rebuild (scripts/lib/app-env.sh, PT-196).

scripts/load-app-env.sh saves them in Keychain as well as the store, and `cluster.sh up`
copies them back into a new cluster's store, as Slack's token is (PT-103). `security` and
`kubectl` are stubs here that log their arguments: no value may reach an argument or the
output, and what reaches the store is the dotenv file as it was loaded.
"""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "scripts/lib/app-env.sh"

# Keychain in a directory, one file per item. -i takes commands on stdin and, like the real
# one, refuses a line of 4000 characters or more (run on macOS, PT-196).
SECURITY = r"""#!/bin/bash
echo "$*" >>"$STUBS/security.args"
item() { while (($#)); do [[ $1 == -s ]] && { echo "$2"; return; }; shift; done; }
case $1 in
  -i)
    while IFS= read -r line; do
      ((${#line} < 4000)) || exit 1
      # shellcheck disable=SC2086
      set -- $line
      s=$(item "$@"); w=${line##* -w }
      printf %s "$w" >"$STUBS/keychain/$s"
    done ;;
  find-generic-password)
    s=$(item "$@"); [[ -f $STUBS/keychain/$s ]] || exit 44
    if [[ $* == *" -w"* ]]; then cat "$STUBS/keychain/$s"; fi ;;
  delete-generic-password)
    s=$(item "$@"); [[ -f $STUBS/keychain/$s ]] || exit 44
    rm "$STUBS/keychain/$s" ;;
esac
"""

# A secret read from stdin is the store's content: keep it to compare.
KUBECTL = r"""#!/bin/bash
echo "$*" >>"$STUBS/kubectl.args"
case " $* " in
  *" --from-env-file=/dev/stdin "*) cat >"$STUBS/copied.env"; echo "kind: Secret" ;;
  *" create "*) echo "kind: Secret" ;;
  *" label "*|*" apply "*) cat >/dev/null ;;
  *" get secret "*) echo "API_KEY GITHUB_APP_KEY " ;;
esac
"""

# Values to look for: one long enough to need several Keychain pieces.
VALUES = ["sk-live-0123456789abcdef", "LS0tLS1CRUdJTi" + "QUJDRA" * 900]


def _stubs(tmp_path: Path) -> Path:
    (tmp_path / "keychain").mkdir()
    for name, body in [("security", SECURITY), ("kubectl", KUBECTL)]:
        stub = tmp_path / name
        stub.write_text(body)
        stub.chmod(0o755)
    return tmp_path


def _run(stubs: Path, cmd: list[str], env: dict[str, str] | None = None) -> str:
    done = subprocess.run(
        cmd,
        env={"PATH": f"{stubs}:/usr/bin:/bin", "STUBS": str(stubs), "USER": "me", **(env or {})},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout + done.stderr


def _load(stubs: Path, dotenv: str, **env: str) -> str:
    file = stubs / "deploybot.env"
    file.write_text(dotenv)
    return _run(stubs, [str(ROOT / "scripts/load-app-env.sh"), "deploybot", str(file)], env)


def _copy(stubs: Path) -> str:
    script = f"ROOT={ROOT}; source {LIB}; app_envs_to_store kind-shortly"
    return _run(stubs, ["bash", "-c", script])


def _no_value_leaks(stubs: Path, *outputs: str) -> None:
    logs = [(stubs / f).read_text() for f in ("security.args", "kubectl.args")]
    for value in VALUES:
        for text in [*logs, *outputs]:
            assert value[:16] not in text


def test_loaded_keys_come_back_on_up_and_no_value_shows(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path)
    dotenv = f"API_KEY={VALUES[0]}\nGITHUB_APP_KEY={VALUES[1]}\n"
    loaded = _load(stubs, dotenv)
    assert "secret-store/deploybot holds: API_KEY GITHUB_APP_KEY" in loaded
    assert "easypeasyops-app-env.deploybot.*" in loaded
    pieces = sorted(p.name for p in (stubs / "keychain").iterdir())
    assert len(pieces) > 1
    assert pieces[0] == "easypeasyops-app-env.deploybot.0"

    copied = _copy(stubs)
    assert copied == "app keys: deploybot's copied from Keychain into secret-store/deploybot\n"
    assert (stubs / "copied.env").read_text() == dotenv
    # One pipeline's two ends: they run at once, so either may log first.
    last = (stubs / "kubectl.args").read_text().splitlines()[-2:]
    create, apply = sorted(last, key=lambda line: " apply " in line)
    assert "--context kind-shortly -n secret-store create secret generic deploybot" in create
    assert "--field-manager=load-app-env --force-conflicts" in apply
    _no_value_leaks(stubs, loaded, copied)


def test_a_shorter_reload_leaves_no_old_pieces(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path)
    _load(stubs, f"API_KEY={VALUES[0]}\nGITHUB_APP_KEY={VALUES[1]}\n")
    _load(stubs, f"API_KEY={VALUES[0]}\n")
    assert [p.name for p in (stubs / "keychain").iterdir()] == ["easypeasyops-app-env.deploybot.0"]
    _copy(stubs)
    assert (stubs / "copied.env").read_text() == f"API_KEY={VALUES[0]}\n"


def test_e2e_placeholders_stay_out_of_keychain(tmp_path: Path) -> None:
    stubs = _stubs(tmp_path)
    _load(stubs, "API_KEY=e2e-placeholder\n", KEYCHAIN="0")
    assert not list((stubs / "keychain").iterdir())
    e2e = (ROOT / "scripts/kind-e2e.sh").read_text()
    assert 'KEYCHAIN=0 "$ROOT/scripts/load-app-env.sh"' in e2e
    # Nothing in Keychain: up copies nothing, and makes nothing.
    assert _copy(stubs) == ""
    assert not (stubs / "kubectl.args").read_text().count("--context")


def test_up_copies_the_apps_keys() -> None:
    text = (ROOT / "scripts/cluster.sh").read_text()
    assert 'source "$ROOT/scripts/lib/app-env.sh"' in text
    assert 'app_envs_to_store "$CONTEXT"' in text
