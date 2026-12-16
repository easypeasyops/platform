"""expiries.yaml and scripts/expiries.py (PT-292): the list is well formed, and the script
prints a message only when an entry is past due, due within 30 days, or of unknown date."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/expiries.py"


def _entry(**fields: Any) -> dict[str, Any]:
    return {
        "name": "SOME_TOKEN",
        "expires": "2027-03-15",
        "what": "a token",
        "where": "Secret SOME_TOKEN",
        "used_by": "some.yml",
        "renew": "make a new one, then gh secret set SOME_TOKEN",
    } | fields


def _run(
    tmp_path: Path, entries: list[dict[str, Any]], today: str
) -> subprocess.CompletedProcess[str]:
    file = tmp_path / "expiries.yaml"
    # Dates unquoted, as a person writes them: YAML reads them as dates.
    file.write_text(yaml.safe_dump({"expiries": entries}).replace("'", ""))
    return subprocess.run(
        [sys.executable, SCRIPT, "--file", file, "--today", today],
        capture_output=True,
        text=True,
    )


def test_the_repo_list_is_well_formed_and_names_the_tokens() -> None:
    run = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    listed = yaml.safe_load((ROOT / "expiries.yaml").read_text())["expiries"]
    entries = {e["name"]: e for e in listed}
    assert str(entries["ZTEST_GH_TOKEN"]["expires"]) == "2027-03-15"
    assert "CONFLUENCE_API_TOKEN" in entries


def test_nothing_due_prints_nothing(tmp_path: Path) -> None:
    run = _run(tmp_path, [_entry()], today="2027-02-12")  # 31 days before
    assert (run.returncode, run.stdout) == (0, "")


@pytest.mark.parametrize(
    ("expires", "said"),
    [
        ("2027-03-15", "expires 2027-03-15, in 30 days"),
        ("2027-02-13", "expires 2027-02-13, in 0 days"),
        ("2027-02-01", "expired 2027-02-01"),
        ("unknown", "expiry date unknown"),
    ],
)
def test_a_due_entry_is_named_with_how_to_renew_it(tmp_path: Path, expires: str, said: str) -> None:
    run = _run(tmp_path, [_entry(), _entry(name="DUE_TOKEN", expires=expires)], today="2027-02-13")
    assert run.returncode == 0, run.stderr
    lines = run.stdout.splitlines()
    assert lines[0].startswith("Due within 30 days")
    due = [line for line in lines if "DUE_TOKEN" in line]
    assert len(due) == 1
    assert said in due[0]
    assert "Renew: make a new one" in due[0]


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        (_entry(expires=None), "SOME_TOKEN: no expires"),
        (_entry(expires="soon"), "not a YYYY-MM-DD date or unknown"),
        (_entry(expires="2027-03-15 10:00:00"), "not a YYYY-MM-DD date or unknown"),
        (_entry(renew=""), "SOME_TOKEN: no renew"),
        ({k: v for k, v in _entry().items() if k != "renew"}, "SOME_TOKEN: no renew"),
        (_entry(where="ghp_" + "a1B2" * 9), "where looks like it holds a token"),
        (_entry(what="github_pat_11ABC"), "what looks like it holds a token"),
        (_entry(renew="xoxb-123-456"), "renew looks like it holds a token"),
        (_entry(where="Ab3" * 15), "where looks like it holds a token"),
        (_entry(where="some-app-private-key-" * 3), None),
    ],
)
def test_a_malformed_entry_fails_and_prints_no_message(
    tmp_path: Path, entry: dict[str, Any], problem: str | None
) -> None:
    run = _run(tmp_path, [entry], today="2027-03-20")  # past due: it would post
    if problem is None:  # a long hyphenated name is no token
        assert run.returncode == 0, run.stderr
        return
    assert run.returncode == 1
    assert run.stdout == ""
    assert problem in run.stderr
