"""The weekly GKE run (PT-120): .github/workflows/gke-e2e.yml and scripts/gke-run.sh.

Nothing here calls GCP. The workflow is dormant until the foundation's repository
variables exist; once awake, a failed or cancelled run still tears down, in order (what
Kubernetes made in GCP, then Terraform's own, then a check that nothing is left). A
workflow that acts as CI in GCP must be one the foundation's provider admits.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"


def _workflow(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text())
    return loaded


def _gcp_workflows() -> set[str]:
    return {
        p.name
        for p in WORKFLOWS.glob("*.yml")
        if "uses: google-github-actions/auth@" in p.read_text()
    }


def test_every_workflow_acting_in_gcp_is_admitted_by_the_foundation() -> None:
    """The provider admits a token only from the workflows in ci_workflows (wif.tf): one
    missing there fails auth with "rejected by the attribute condition"."""
    variables = (ROOT / "infra/gcp/foundation/variables.tf").read_text()
    block = variables[variables.index('variable "ci_workflows"') :]
    default = re.search(r"default\s*=\s*\[([^\]]*)\]", block)
    assert default
    assert set(re.findall(r'"([^"]+)"', default[1])) == _gcp_workflows()


@pytest.mark.parametrize("name", sorted(_gcp_workflows()))
def test_gcp_workflows_sleep_until_the_foundation_is_bootstrapped(name: str) -> None:
    """A job that authenticates to GCP is gated; its report job (scripts/run-issue.sh) runs
    only after it ran, so a skipped one reports nothing."""
    for job in _workflow(name)["jobs"].values():
        if any("google-github-actions/auth@" in s.get("uses", "") for s in job["steps"]):
            assert job["if"] == "vars.GCP_WORKLOAD_IDENTITY_PROVIDER != ''"
        else:
            assert "result == 'failure' || needs." in job["if"]


def test_the_run_tears_down_in_order_whatever_happened() -> None:
    steps = _workflow("gke-e2e.yml")["jobs"]["gke"]["steps"]
    names = [s.get("name", s.get("uses", "")) for s in steps]
    teardown = ["Drain what Kubernetes made in GCP", "Destroy the cluster", "Nothing left in GCP"]
    at = [names.index(n) for n in teardown]
    assert at == sorted(at)
    assert at[0] > names.index("The apps, as kind's e2e checks them")
    for i in at:
        assert steps[i]["if"].startswith("always() && ")
    assert "scripts/gke-run.sh drain" in steps[at[0]]["run"]
    assert "terraform destroy" in steps[at[1]]["run"]
    assert "scripts/gke-run.sh leftovers" in steps[at[2]]["run"]


def _gke_run(
    tmp_path: Path, *args: str, listed: dict[str, str] | None = None, refused: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """scripts/gke-run.sh with a fake gcloud: `listed` maps the start of a list command
    ("compute disks list") to what it prints, the others print nothing; `refused` is one
    that fails. Returns the run and the delete commands gcloud was given."""
    calls = tmp_path / "deletes"
    cases = "".join(f'  "{k}"*) echo "{v}" ;;\n' for k, v in (listed or {}).items())
    if refused:
        cases = f'  "{refused}"*) echo refused >&2; exit 1 ;;\n' + cases
    gcloud = tmp_path / "gcloud"
    deletes = f'  *" delete "*|"storage rm "*) echo "$*" >>{calls} ;;\n'
    gcloud.write_text(f'#!/usr/bin/env bash\ncase "$*" in\n{deletes}{cases}  *) ;;\nesac\n')
    gcloud.chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/gke-run.sh", *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STATE_BUCKET": "p-tfstate"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run, calls.read_text().splitlines() if calls.exists() else []


def test_check_takes_the_apps_namespaces_not_the_provenance_canarys(tmp_path: Path) -> None:
    """GKE run 46810744072: the canary's namespace carries the app label (the policies treat
    it as shortly's) but holds no workload, and `check` failed on it. The ApplicationSet
    sets the app and the env label; the canary's Application only the app's. A fake kubectl
    answers `get ns -l` by those labels, and calls every app's environment off, so no
    e2e_checks run."""
    labels = {
        "shortly-staging": "easypeasyops.github.io/app easypeasyops.github.io/env",
        "provenance-canary": "easypeasyops.github.io/app",
    }
    namespaces = "".join(f'  ns {n} "{v}"\n' for n, v in labels.items())
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        "ns() { for k in ${sel//,/ }; do"
        ' [[ " $2 " == *" $k "* ]] || return 0; done; echo "namespace/$1"; }\n'
        'case "$*" in\n'
        '  *"get gateway"*) echo 203.0.113.1 ;;\n'
        '  *"get application"*) echo true ;;\n'
        '  "get ns -l "*) sel=$4\n'
        f"{namespaces}"
        "  ;;\n"
        "esac\n"
    )
    kubectl.chmod(0o755)
    run, _ = _gke_run(tmp_path, "check")
    assert run.returncode == 0, run.stderr
    assert "== shortly-staging: off" in run.stdout
    assert "provenance-canary" not in run.stdout


LEFTOVERS = ("leftovers", "gh-1-1", "2026-11-21T00:00:00Z")


def test_nothing_left_passes(tmp_path: Path) -> None:
    run, _ = _gke_run(tmp_path, *LEFTOVERS)
    assert run.returncode == 0, run.stderr
    assert "run gh-1-1 left nothing" in run.stdout


def test_a_leftover_disk_fails_and_is_named(tmp_path: Path) -> None:
    run, _ = _gke_run(tmp_path, *LEFTOVERS, listed={"compute disks list": "pvc-0123"})
    assert run.returncode == 1
    assert "disk pvc-0123" in run.stdout
    assert "left 1 resources in GCP" in run.stderr


DISK = "https://www.googleapis.com/compute/v1/projects/p/zones/us-west1-b/disks/pvc-0123"


def test_the_reaper_deletes_what_a_run_left_and_goes_red(tmp_path: Path) -> None:
    listed = {
        "container clusters list": "platform-gh-1-1 us-west1-b",
        "compute disks list": DISK,
        "storage objects list": "gke/gh-1-1/default.tfstate",
    }
    run, deletes = _gke_run(tmp_path, "reap", listed=listed)
    assert run.returncode == 1
    assert "reaped 3 resources" in run.stderr
    assert deletes == [
        "container clusters delete platform-gh-1-1 --location us-west1-b --quiet",
        f"compute disks delete {DISK} --quiet",
        "storage rm gs://p-tfstate/gke/gh-1-1/default.tfstate --quiet",
    ]


def test_a_dry_run_deletes_nothing(tmp_path: Path) -> None:
    run, deletes = _gke_run(tmp_path, "reap", "--dry-run", listed={"compute disks list": DISK})
    assert run.returncode == 0, run.stderr
    assert f"reap disks {DISK}" in run.stdout
    assert deletes == []


def test_nothing_to_reap_is_green(tmp_path: Path) -> None:
    run, deletes = _gke_run(tmp_path, "reap")
    assert run.returncode == 0, run.stderr
    assert "nothing older than" in run.stdout
    assert deletes == []


def test_a_refused_list_fails_the_reap_rather_than_reading_as_empty(tmp_path: Path) -> None:
    run, _ = _gke_run(tmp_path, "reap", refused="compute addresses list")
    assert run.returncode != 0
    assert "nothing older than" not in run.stdout


def _gke_run_cost(
    tmp_path: Path, *args: str, dataset: bool = True, tables: str = "", labelled: int = 3
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """scripts/gke-run-cost.sh with a fake gcloud and bq: `dataset` is whether billing_export
    exists, `tables` what `bq ls` prints, `labelled` the run's rows with a run-id label.
    Returns the run and the bq commands given."""
    calls = tmp_path / "bq-calls"
    (tmp_path / "gcloud").write_text("#!/usr/bin/env bash\necho p\n")
    show = "" if dataset else "    exit 1 ;;\n"
    (tmp_path / "bq").write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>{calls}\ncase "$*" in\n'
        f'  *" show "*)\n{show}    ;;\n  *" ls "*) echo "{tables}" ;;\n'
        f'  *"COUNT(*)"*) printf "f0_\\n{labelled}\\n" ;;\nesac\n'
    )
    for tool in ("gcloud", "bq"):
        (tmp_path / tool).chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/gke-run-cost.sh", *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run, calls.read_text().splitlines() if calls.exists() else []


def test_the_cost_waits_quietly_for_the_dataset_and_the_export(tmp_path: Path) -> None:
    run, calls = _gke_run_cost(tmp_path, dataset=False)
    assert run.returncode == 0, run.stderr
    assert "No dataset billing_export in p" in run.stdout
    run, calls = _gke_run_cost(tmp_path)
    assert run.returncode == 0, run.stderr
    assert "No detailed usage cost export" in run.stdout
    assert not [c for c in calls if " query " in c]


def test_the_cost_of_a_given_run_is_queried_in_the_gcloud_project(tmp_path: Path) -> None:
    run, calls = _gke_run_cost(
        tmp_path, "gh-1-1", tables="gcp_billing_export_resource_v1_0X0X0X_0X0X0X_0X0X0X"
    )
    assert run.returncode == 0, run.stderr
    query = [c for c in calls if " query " in c]
    assert len(query) == 2
    assert all(q.startswith("--project_id=p --quiet query ") for q in query)
    assert all("--parameter=run::gh-1-1" in q for q in query)


def test_the_cost_says_so_when_no_run_is_in_the_export_yet(tmp_path: Path) -> None:
    tables = "gcp_billing_export_resource_v1_0X0X0X_0X0X0X_0X0X0X"
    run, calls = _gke_run_cost(tmp_path, "gh-1-1", tables=tables, labelled=0)
    assert run.returncode == 0, run.stderr
    assert "No gh-1-1 with a run-id label in billing_export yet" in run.stdout
    assert len([c for c in calls if " query " in c]) == 1
    run, _ = _gke_run_cost(tmp_path, tables=tables, labelled=0)
    assert "No run with a run-id label in billing_export yet" in run.stdout


def test_a_merge_that_changes_what_the_run_tests_starts_one_at_a_time() -> None:
    """PT-139: a push to main on these paths runs it (the provider admits main, and only
    main); runs never overlap, the reaper and `leftovers` assume one at a time."""
    workflow = _workflow("gke-e2e.yml")
    on = workflow[True]  # type: ignore[index] # YAML 1.1 reads the key `on` as a boolean
    assert set(on) == {"schedule", "workflow_dispatch", "push"}
    assert on["push"]["branches"] == ["main"]
    paths = on["push"]["paths"]
    assert paths == [
        "infra/gcp/**",
        "deploy/profiles/gke/**",
        "scripts/gke-run.sh",
        "scripts/lib/e2e-checks.sh",
        ".github/workflows/gke-e2e.yml",
    ]
    for path in paths:
        assert list(ROOT.glob(path.replace("**", "*"))), f"{path} matches nothing"
    assert workflow["concurrency"] == {"group": "gke-e2e", "cancel-in-progress": False}
    wif = (ROOT / "infra/gcp/foundation/wif.tf").read_text()
    assert "\"assertion.ref == 'refs/heads/main'\"" in wif
