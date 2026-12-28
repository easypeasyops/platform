"""scripts/load-staging-status-key.sh (PT-353): the GitHub App's private key from Keychain, where
`scripts/staging-status.py load-key` keeps it, or from a .pem file, into the store's Secret
`staging-status`. `security` and `kubectl` are stubs that log their arguments: no piece of the
key may reach an argument or the output.
"""

import base64
import hashlib
import importlib.util
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.test_app_env_keychain import SECURITY

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/load-staging-status-key.sh"
_spec = importlib.util.spec_from_file_location("staging_status", ROOT / "scripts/staging-status.py")
assert _spec
assert _spec.loader
status: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(status)

# What is created from stdin is the store's content: keep it to compare.
KUBECTL = r"""#!/bin/bash
echo "$*" >>"$STUBS/kubectl.args"
case " $* " in
  *" --from-file=private-key=/dev/stdin "*) cat >"$STUBS/stored.pem"; echo "kind: Secret" ;;
  *" apply "*) cat >/dev/null ;;
esac
"""

# PEM in shape only, made at run time so no secret scanner trips on it; several pieces long.
BODY = [
    base64.b64encode(hashlib.sha512(str(i).encode()).digest()).decode()[:64] for i in range(120)
]
MARK = "PRIVATE KEY-----"
PEM = "\n".join([f"-----BEGIN RSA {MARK}", *BODY, f"-----END RSA {MARK}", ""]).encode()


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    (tmp_path / "keychain").mkdir()
    for name, body in [("security", SECURITY), ("kubectl", KUBECTL)]:
        stub = tmp_path / name
        stub.write_text(body)
        stub.chmod(0o755)
    return tmp_path


def _keychain(stubs: Path, content: bytes) -> None:
    """The pieces as load-key leaves them."""
    b64 = base64.b64encode(content).decode()
    for n, start in enumerate(range(0, len(b64), status.KEY_PIECE)):
        piece = b64[start : start + status.KEY_PIECE]
        (stubs / f"keychain/{status.KEY_SERVICE}.{n}").write_text(piece)


def _run(stubs: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args],
        env={"PATH": f"{stubs}:/usr/bin:/bin", "STUBS": str(stubs), "USER": "me", **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _log(stubs: Path, name: str) -> str:
    path = stubs / name
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize(
    ("source", "env", "context"),
    [("keychain", {}, "kind-shortly"), ("file", {"CONTEXT": "other"}, "other")],
)
def test_the_store_gets_the_exact_key_and_no_piece_of_it_shows(
    stubs: Path, source: str, env: dict[str, str], context: str
) -> None:
    args: list[str] = []
    if source == "keychain":
        _keychain(stubs, PEM)
        assert len(list((stubs / "keychain").iterdir())) > 1
    else:
        pem = stubs / "app.pem"
        pem.write_bytes(PEM)
        args = [str(pem)]
    done = _run(stubs, *args, **env)
    assert done.returncode == 0, done.stderr
    assert (stubs / "stored.pem").read_bytes() == PEM
    if source == "file":
        assert not (stubs / "security.args").exists()

    calls = _log(stubs, "kubectl.args").splitlines()
    (create,) = (c for c in calls if " create " in f" {c} ")
    (apply,) = (c for c in calls if " apply " in f" {c} ")
    for call in (create, apply):
        assert f"--context {context}" in call
    assert "-n secret-store" in create or "--namespace secret-store" in create
    assert "create secret generic staging-status " in create
    assert "--dry-run=client" in create
    assert "--server-side" in apply

    shown = [done.stdout, done.stderr, _log(stubs, "kubectl.args"), _log(stubs, "security.args")]
    encoded = base64.b64encode(PEM).decode()
    for secret in (BODY[0][:16], BODY[-1][:16], encoded[:16], encoded[4000:4016]):
        for text in shown:
            assert secret not in text


def _refused(stubs: Path, done: subprocess.CompletedProcess[str], *says: str) -> None:
    output = (done.stdout + done.stderr).lower()
    assert done.returncode != 0
    assert any(word in output for word in says), output
    assert " apply " not in _log(stubs, "kubectl.args")


@pytest.mark.parametrize("content", [None, b"not a key\n"], ids=["none", "not-a-pem"])
def test_no_usable_key_in_keychain_is_refused(stubs: Path, content: bytes | None) -> None:
    if content is not None:
        _keychain(stubs, content)
    _refused(stubs, _run(stubs), "load-key")


@pytest.mark.parametrize(
    "content",
    [b"not a key\n", f"-----BEGIN PUBLIC KEY-----\n{BODY[0]}\n-----END PUBLIC KEY-----\n".encode()],
    ids=["text", "public-key"],
)
def test_a_file_that_is_no_private_key_is_refused(stubs: Path, content: bytes) -> None:
    pem = stubs / "app.pem"
    pem.write_bytes(content)
    _refused(stubs, _run(stubs, str(pem)), "private key", ".pem")
