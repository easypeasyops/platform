"""scripts/check-workflow-inputs.py (PT-311): a PR must not break the apps pinned to main.

Each test builds base/head workflow folders and an apps folder in tmp_path, runs the script
from the repo root, and reads its stdout lines and exit code.
"""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check-workflow-inputs.py"
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
REPOSITORY = f"{CONFIG['github']['org']}/{CONFIG['github']['repo']}"
SHA = "a" * 40
WORKFLOW = "reusable-x.yml"


def _workflow(**inputs: dict[str, object]) -> str:
    return yaml.safe_dump({"on": {"workflow_call": {"inputs": inputs}}})


def _ci(*sent: str) -> str:
    lines = ["jobs:", "  build:", f"    uses: {REPOSITORY}/.github/workflows/{WORKFLOW}@{SHA}"]
    if sent:
        lines.append("    with:")
        lines += [f"      {name}: v" for name in sent]
    return "\n".join(lines) + "\n"


def _line(ci: str, needle: str) -> int:
    """1-based line of the first line containing needle."""
    return next(n for n, text in enumerate(ci.splitlines(), 1) if needle in text)


def _run(tmp_path: Path, base: str, head: str, ci: str | None) -> tuple[int, list[str]]:
    for name, text in (("base", base), ("head", head)):
        (tmp_path / name).mkdir()
        (tmp_path / name / WORKFLOW).write_text(text)
    app = tmp_path / "apps/shop"
    app.mkdir(parents=True)
    (app / "platform.lock").write_text(f"{REPOSITORY}@{SHA}\n")
    if ci is not None:
        (app / "ci.yml").write_text(ci)
    done = subprocess.run(
        [
            *["uv", "run", "--script", str(SCRIPT)],
            *["--base", str(tmp_path / "base"), "--head", str(tmp_path / "head")],
            *["--apps", str(tmp_path / "apps")],
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    marked = [x for x in done.stdout.splitlines() if x.startswith("::")]
    return done.returncode, marked


def test_a_removed_input_an_app_sends_is_an_error_on_its_key_line(tmp_path: Path) -> None:
    """Fails if the break isn't reported (exit 1) with the app, ci.yml and the key's line."""
    ci = _ci("keep", "gone")
    code, lines = _run(
        tmp_path,
        _workflow(keep={"type": "string"}, gone={"type": "string"}),
        _workflow(keep={"type": "string"}),
        ci,
    )
    assert code == 1
    [error] = lines
    assert error.startswith("::error::")
    assert "shop" in error
    assert "gone" in error
    assert f".github/workflows/ci.yml:{_line(ci, 'gone:')}" in error


def test_a_removed_input_no_app_sends_passes(tmp_path: Path) -> None:
    """Fails if removing an input nobody sends was flagged."""
    code, lines = _run(
        tmp_path,
        _workflow(keep={"type": "string"}, gone={"type": "string"}),
        _workflow(keep={"type": "string"}),
        _ci("keep"),
    )
    assert (code, lines) == (0, [])


def test_adding_an_optional_input_passes(tmp_path: Path) -> None:
    """Fails if a new optional input counted as a break."""
    code, lines = _run(
        tmp_path,
        _workflow(keep={"type": "string"}),
        _workflow(keep={"type": "string"}, extra={"type": "string", "required": False}),
        _ci("keep"),
    )
    assert (code, lines) == (0, [])


def test_a_newly_required_input_an_app_omits_is_an_error_on_the_uses_line(
    tmp_path: Path,
) -> None:
    """Fails if the break isn't reported on the job's uses: line, naming the input."""
    ci = _ci()
    code, lines = _run(
        tmp_path,
        _workflow(token={"type": "string"}),
        _workflow(token={"type": "string", "required": True}),
        ci,
    )
    assert code == 1
    [error] = lines
    assert error.startswith("::error::")
    assert "shop" in error
    assert "token" in error
    assert f".github/workflows/ci.yml:{_line(ci, 'uses:')}" in error


def test_an_app_without_ci_yml_warns_and_passes(tmp_path: Path) -> None:
    """Fails if a missing ci.yml was an error, or went unmentioned."""
    code, lines = _run(
        tmp_path,
        _workflow(keep={"type": "string"}, gone={"type": "string"}),
        _workflow(keep={"type": "string"}),
        None,
    )
    assert code == 0
    [warning] = lines
    assert warning.startswith("::warning::")
    assert "shop" in warning
