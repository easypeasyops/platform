"""scripts/dependency-diff.py (PT-211): what a dependency PR adds, removes and changes, checked
on a throwaway repo as CI sees a pull request (a merge commit whose first parent is main).
"""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/dependency-diff.py"
LOCK = "tools/app/uv.lock"
TF_LOCK = "infra/x/.terraform.lock.hcl"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _uv_lock(**versions: str) -> str:
    return "version = 1\n" + "".join(
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        for name, version in versions.items()
    )


def _write(repo: Path, path: str, text: str) -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main, with a uv.lock and a Terraform lock."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _write(tmp_path, LOCK, _uv_lock(fastapi="1.0.0", idna="3.20", gone="1.0"))
    _write(
        tmp_path,
        TF_LOCK,
        'provider "registry.terraform.io/hashicorp/google" {\n  version     = "6.0.0"\n}\n',
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "main")
    return tmp_path


def _pull_request(repo: Path, files: dict[str, str], tmp_path: Path) -> tuple[str, str]:
    """Commit files on a branch, merge it into main as CI does, and run the script there."""
    _git(repo, "switch", "-qc", "bump")
    for path, text in files.items():
        _write(repo, path, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "bump")
    _git(repo, "switch", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "bump")
    output = tmp_path / "github_output"
    found = subprocess.run(
        [str(SCRIPT)],
        cwd=repo,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=True,
    )
    return found.stdout, output.read_text()


def test_a_new_transitive_package_is_listed_and_counted(repo: Path, tmp_path: Path) -> None:
    lock = _uv_lock(fastapi="1.1.0", idna="3.20", newdep="0.1")
    text, output = _pull_request(repo, {LOCK: lock}, tmp_path)
    assert "| added | `newdep` |  | 0.1 |" in text
    assert "| removed | `gone` | 1.0 |  |" in text
    assert "| changed | `fastapi` | 1.0.0 | 1.1.0 |" in text
    assert "idna" not in text
    assert output == "added=1\n"


def test_a_version_only_bump_adds_nothing(repo: Path, tmp_path: Path) -> None:
    lock = _uv_lock(fastapi="1.0.0", idna="3.22", gone="1.0")
    text, output = _pull_request(repo, {LOCK: lock}, tmp_path)
    assert "| changed | `idna` | 3.20 | 3.22 |" in text
    assert output == "added=0\n"


def test_a_terraform_provider_bump_is_listed(repo: Path, tmp_path: Path) -> None:
    lock = 'provider "registry.terraform.io/hashicorp/google" {\n  version     = "6.1.0"\n}\n'
    text, output = _pull_request(repo, {TF_LOCK: lock}, tmp_path)
    assert "| changed | `registry.terraform.io/hashicorp/google` | 6.0.0 | 6.1.0 |" in text
    assert output == "added=0\n"


def test_no_lockfile_change(repo: Path, tmp_path: Path) -> None:
    text, output = _pull_request(repo, {"README.md": "hi\n"}, tmp_path)
    assert text == "No lockfile changes.\n\n"
    assert output == "added=0\n"
