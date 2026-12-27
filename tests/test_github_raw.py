"""Downloads from raw.githubusercontent.com survive its 503s (PT-370): scripts/lib/github_raw.py
for one file, scripts/validate-manifests.sh for kubeconform's schemas. A wrong path or a wrong
manifest still fails at once. Nothing here reaches the network or Docker.
"""

import importlib.util
import io
import os
import subprocess
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
URL = "https://raw.githubusercontent.com/someorg/someapp/main/values.yaml"

_spec = importlib.util.spec_from_file_location("github_raw", ROOT / "scripts/lib/github_raw.py")
assert _spec
assert _spec.loader
github_raw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(github_raw)


@pytest.fixture(autouse=True)
def server_not_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_raw, "gave_up", False)


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "Backend.max_conn reached", Message(), io.BytesIO())


def _read(
    monkeypatch: pytest.MonkeyPatch, answers: list[Exception | bytes]
) -> tuple[bytes | Exception, int, list[float]]:
    """read(URL) with these answers in turn: what it gave, the tries it took and its pauses."""
    tries = 0
    pauses: list[float] = []

    def urlopen(url: str, timeout: int) -> io.BytesIO:
        nonlocal tries
        answer = answers[min(tries, len(answers) - 1)]
        tries += 1
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", pauses.append)
    try:
        return github_raw.read(URL), tries, pauses
    except OSError as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()
        return error, tries, pauses


def test_a_503_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _read(monkeypatch, [_http(503), _http(503), b"ok"]) == (b"ok", 3, [2, 5])


@pytest.mark.parametrize(
    "problem", [urllib.error.URLError("reset"), ConnectionResetError(), TimeoutError()]
)
def test_a_dropped_connection_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, problem: Exception
) -> None:
    assert _read(monkeypatch, [problem, b"ok"]) == (b"ok", 2, [2])


def test_a_404_fails_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    error, tries, pauses = _read(monkeypatch, [_http(404), b"ok"])
    assert isinstance(error, urllib.error.HTTPError)
    assert (error.code, tries, pauses) == (404, 1, [])


def test_a_server_that_stays_down_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    error, tries, _ = _read(monkeypatch, [_http(503)])
    assert isinstance(error, urllib.error.HTTPError)
    assert (error.code, tries) == (503, 5)
    # The next file isn't waited for as long: the check has minutes, and several files.
    error, tries, pauses = _read(monkeypatch, [_http(503)])
    assert isinstance(error, urllib.error.HTTPError)
    assert (error.code, tries, pauses) == (503, 1, [])


# kubeconform's answers in turn, from the files in $FAKE/answers; it keeps one schema a run.
DOCKER = r"""#!/usr/bin/env bash
[[ "$*" == *" kubeconform "* ]] || exit 0 # pluto
echo "$*" >>"$FAKE/calls"
n=$(wc -l <"$FAKE/calls" | tr -d ' ')
answer=$FAKE/answers/$n
if [[ ! -f $answer ]]; then
  touch "$FAKE/tmp/kubeconform-schemas/schema-$n" 2>/dev/null
  exit 0
fi
cat "$answer"
exit 1
"""
DOWNLOAD = "x.yaml - Deployment x failed validation: failed downloading schema at https://raw: gone"
MISSING = "x.yaml - Thing x failed validation: could not find schema for Thing"
INVALID = "x.yaml - Deployment x is invalid: additional properties 'nope' not allowed"


def _validate(
    tmp_path: Path, answers: list[str], kept: int = 0
) -> tuple[subprocess.CompletedProcess[str], int]:
    (tmp_path / "bin").mkdir()
    (tmp_path / "answers").mkdir()
    schemas = tmp_path / "tmp/kubeconform-schemas"
    schemas.mkdir(parents=True)
    for i in range(kept):
        (schemas / f"kept-{i}").touch()
    for i, answer in enumerate(answers, start=1):
        (tmp_path / f"answers/{i}").write_text(answer + "\n")
    for name, text in {"docker": DOCKER, "sleep": "#!/bin/sh\n"}.items():
        (tmp_path / "bin" / name).write_text(text)
        (tmp_path / "bin" / name).chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/validate-manifests.sh", "x.yaml"],
        env={
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "FAKE": str(tmp_path),
            "RUNNER_TEMP": str(tmp_path / "tmp"),
            "KUBECONFORM": "kubeconform",
            "PLUTO": "pluto",
            "CRDS": "https://raw.githubusercontent.com/someorg/crds/abc123",
            "K8S_VERSION": "1.37.0",
            "K8S_NEXT": "1.38.0",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return run, len((tmp_path / "calls").read_text().splitlines())


def test_a_schema_download_that_fails_is_tried_again(tmp_path: Path) -> None:
    run, calls = _validate(tmp_path, [DOWNLOAD, DOWNLOAD], kept=3)
    assert run.returncode == 0, run.stdout + run.stderr
    assert calls == 4  # twice more for the first version, once for the next
    assert "schemas: 3 from the cache, 2 downloaded" in run.stdout


@pytest.mark.parametrize("answer", [MISSING, INVALID])
def test_a_wrong_manifest_fails_at_once(tmp_path: Path, answer: str) -> None:
    run, calls = _validate(tmp_path, [answer])
    assert (run.returncode, calls) == (1, 1), run.stdout + run.stderr


def test_a_schema_that_never_downloads_fails(tmp_path: Path) -> None:
    run, calls = _validate(tmp_path, [DOWNLOAD] * 9)
    assert (run.returncode, calls) == (1, 4), run.stdout + run.stderr
