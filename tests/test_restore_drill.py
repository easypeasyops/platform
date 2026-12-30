"""The restore drills (PT-44) run scripts/restore-db.sh from a ConfigMap in their namespace:
it must be the script, byte for byte. Regenerate it with
`UPDATE=1 uv run pytest -n 0 tests/test_restore_drill.py`."""

import os
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/restore-db.sh"
CONFIGMAP = ROOT / "deploy/restore-drill/restore-db.configmap.yaml"
HEADER = """\
# Generated from scripts/restore-db.sh: don't edit. The restore drills run it from here
# (deploy/restore-drill/). Regenerate: UPDATE=1 uv run pytest -n 0 tests/test_restore_drill.py
"""


class _Literal(str):
    """A string dumped as a `|` block, so the script reads as itself in the ConfigMap."""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(
    _Literal, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", v, style="|")
)


def _render() -> str:
    doc = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "restore-db", "namespace": "restore-drill"},
        "data": {"restore-db.sh": _Literal(SCRIPT.read_text())},
    }
    return HEADER + yaml.dump(doc, Dumper=_Dumper, sort_keys=False, width=1000)


def test_the_drills_run_the_script_as_it_is_in_git() -> None:
    if os.environ.get("UPDATE"):
        CONFIGMAP.write_text(_render())
    configmap = yaml.safe_load(CONFIGMAP.read_text())
    assert configmap["data"]["restore-db.sh"] == SCRIPT.read_text(), (
        "stale: UPDATE=1 uv run pytest -n 0 tests/test_restore_drill.py"
    )


def _drill_cronjob() -> dict[str, Any]:
    policy = yaml.safe_load((ROOT / "deploy/policies/restore-drill.yaml").read_text())
    (generate,) = policy["spec"]["generate"]
    # The template's CEL placeholders are plain text to YAML: the document parses as it is.
    cronjob: dict[str, Any] = yaml.safe_load(generate["template"]["value"])
    return cronjob


def test_each_database_with_backups_gets_a_drill_that_runs_the_script() -> None:
    """One CronJob per ScheduledBackup (what the chart renders only with backups on), kept in
    step with it and deleted with it, running the script in --drill mode as the drill's
    ServiceAccount."""
    policy = yaml.safe_load((ROOT / "deploy/policies/restore-drill.yaml").read_text())
    spec = policy["spec"]
    assert spec["matchConstraints"]["resourceRules"][0]["resources"] == ["scheduledbackups"]
    assert spec["evaluation"]["synchronize"] == {"enabled": True}
    assert spec["evaluation"]["generateExisting"] == {"enabled": True}
    cronjob = _drill_cronjob()
    assert cronjob["metadata"]["namespace"] == "restore-drill"
    pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "restore-drill"
    (container,) = pod["containers"]
    assert container["command"][:3] == ["bash", "/drill/restore-db.sh", "--drill"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["script"]["configMap"]["name"] == "restore-db"


def test_the_drill_runs_the_service_charts_database_image() -> None:
    """The drill's container is the Postgres image every chart database already pulls (bash
    and coreutils, on the node): when the chart's default moves, the drill moves with it."""
    values = yaml.safe_load((ROOT / "charts/service/values.yaml").read_text())
    (container,) = _drill_cronjob()["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    assert container["image"] == values["database"]["cluster"]["imageName"]


def test_a_drill_the_laptop_slept_through_may_finish_after_waking() -> None:
    """PT-250: activeDeadlineSeconds counts sleep; 900 failed drills that slept mid-run."""
    spec = _drill_cronjob()["spec"]
    assert spec["jobTemplate"]["spec"]["activeDeadlineSeconds"] >= spec["startingDeadlineSeconds"]


REFUSED = (
    "Error from server (InternalError): Internal error occurred: failed calling webhook "
    '"mcluster.cnpg.io": failed to call webhook: Post "https://cnpg-webhook-service.cnpg-system'
    '.svc:443/mutate": dial tcp 10.96.79.251:443: connect: connection refused'
)


def _drill(
    tmp_path: Path, failures: int, error: str
) -> tuple[subprocess.CompletedProcess[str], int]:
    """The drill with a fake kubectl whose first `failures` creations of the copy's Cluster fail
    with `error`, and a sleep that doesn't. Returns the run and how many times it tried; what
    was sent is kept in `sent`."""
    bin_, tries = tmp_path / "bin", tmp_path / "tries"
    bin_.mkdir()
    tries.touch()
    (tmp_path / "error").write_text(error + "\n")
    (bin_ / "kubectl").write_text(f"""#!/bin/bash
case "$*" in
  *" -f -")
    doc=$(cat)
    echo "$doc" >>"{tmp_path}/sent"
    grep -q "kind: Cluster" <<<"$doc" || {{ grep -q "kind: ObjectStore" <<<"$doc"; exit; }}
    echo x >>"{tries}"
    [[ $(grep -c x "{tries}") -gt {failures} ]] || {{ cat "{tmp_path}/error" >&2; exit 1; }} ;;
  *.status.phase*) echo -n "Cluster in healthy state" ;;
  *.status.currentPrimary*) echo -n drill-1 ;;
  *" exec "*) echo public.beats ;;
esac
""")
    (bin_ / "sleep").write_text("#!/bin/bash\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    run = subprocess.run(
        ["bash", str(SCRIPT), "--drill", "shortly-prod/shortly-db"],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"},
        timeout=60,
    )
    return run, len(tries.read_text().splitlines())


def test_a_webhook_not_up_yet_is_tried_again(tmp_path: Path) -> None:
    """PT-368: a drill started on a wake was refused before CloudNativePG's webhook was up."""
    run, tries = _drill(tmp_path, failures=3, error=REFUSED)
    assert run.returncode == 0, run.stderr
    assert tries == 4
    assert "ok:    shortly-prod/shortly-db restored" in run.stdout


def test_an_object_already_created_is_not_sent_again(tmp_path: Path) -> None:
    """PT-416: sending the ObjectStore again, once it exists, makes kubectl download the
    cluster's whole OpenAPI schema to diff it, which the 128Mi drill pod has no memory for."""
    run, _ = _drill(tmp_path, failures=3, error=REFUSED)
    assert run.returncode == 0, run.stderr
    sent = (tmp_path / "sent").read_text()
    assert sent.count("kind: ObjectStore") == 1
    assert sent.count("kind: Cluster") == 4


def test_a_webhook_that_stays_down_fails_the_drill_with_its_error(tmp_path: Path) -> None:
    run, tries = _drill(tmp_path, failures=1000, error=REFUSED)
    assert run.returncode == 1
    assert tries == 36
    assert "the copy wasn't created" in run.stderr
    assert "connection refused" in run.stderr


def test_any_other_refusal_is_not_tried_again(tmp_path: Path) -> None:
    denied = 'admission webhook "vcluster.cnpg.io" denied the request: spec.imageName: Invalid'
    run, tries = _drill(tmp_path, failures=1000, error=denied)
    assert run.returncode == 1
    assert tries == 1
    assert "denied the request" in run.stderr


def _copy_drill() -> dict[str, Any]:
    docs = yaml.safe_load_all((ROOT / "deploy/backup-copy/drill.yaml").read_text())
    (cronjob,) = [d for d in docs if d and d["kind"] == "CronJob"]
    return dict(cronjob)


def test_the_copys_drill_restores_prods_database_from_the_copy_alone(tmp_path: Path) -> None:
    """PT-350: the drill's command, with a fake kubectl that keeps what it creates and a source
    whose own bucket is the laptop's: nothing of that bucket is in the copy's ObjectStore."""
    (container,) = _copy_drill()["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    assert container["command"][:2] == ["bash", "/drill/restore-db.sh"]
    (tmp_path / "kubectl").write_text(f"""#!/bin/bash
echo "$*" >>"{tmp_path}/calls"
case "$*" in
  *" -f -") [[ -s "{tmp_path}/created" ]] && echo --- >>"{tmp_path}/created"
    cat >>"{tmp_path}/created" ;;
  *destinationPath*) echo -n s3://cnpg-backups/shortly-prod ;;
  *endpointURL*) echo -n http://seaweedfs.backups.svc:8333 ;;
  *.spec.imageName*) echo -n postgres@sha256:0 ;;
  *.status.phase*) echo -n "Cluster in healthy state" ;;
  *.status.currentPrimary*) echo -n drill-1 ;;
  *" exec "*) echo public.links ;;
esac
""")
    (tmp_path / "kubectl").chmod(0o755)
    run = subprocess.run(
        ["bash", str(SCRIPT), *container["command"][2:]],
        capture_output=True,
        text=True,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "BUCKET": "p-backup-copy"},
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    assert "shortly-prod/shortly-db restored from gs://p-backup-copy/shortly-prod" in run.stdout
    store, cluster = yaml.safe_load_all((tmp_path / "created").read_text())
    assert store["spec"]["configuration"] == {
        "destinationPath": "gs://p-backup-copy/shortly-prod",
        "googleCredentials": {
            "applicationCredentials": {"name": "backup-copy", "key": "reader.json"}
        },
    }
    (origin,) = cluster["spec"]["externalClusters"]
    assert origin["plugin"]["parameters"] == {
        "barmanObjectName": store["metadata"]["name"],
        "serverName": "shortly-db",
    }
    # Not the 16:00 drill's names, whose cleanup would delete this copy and this one that.
    assert cluster["metadata"]["name"] == "drill-copy-shortly-prod"
    deletes = [c for c in (tmp_path / "calls").read_text().splitlines() if " delete " in c]
    assert deletes
    assert all(" drill-copy-shortly-prod" in c for c in deletes)


def test_the_copys_drill_needs_the_bucket(tmp_path: Path) -> None:
    run = subprocess.run(
        ["bash", str(SCRIPT), "--drill", "shortly-prod/shortly-db", "--off-laptop"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "KUBECONFIG": str(tmp_path / "none")},
    )
    assert run.returncode != 0
    assert "BUCKET" in run.stderr


def test_the_copys_drill_runs_as_the_daily_ones_do() -> None:
    """The same pod but for its command and the bucket's name, and a name that
    DatabaseRestoreDrillFailed matches (drill-.+): it has no alert of its own."""
    copy, daily = _copy_drill(), _drill_cronjob()
    assert copy["metadata"]["namespace"] == "restore-drill"
    assert copy["metadata"]["name"] == "drill-copy-shortly-prod"
    pods = []
    for cronjob in (copy, daily):
        spec = cronjob["spec"]
        (container,) = spec["jobTemplate"]["spec"]["template"]["spec"]["containers"]
        del container["command"], spec["schedule"]
        container["env"] = [e for e in container["env"] if e["name"] != "BUCKET"]
        pods.append(spec)
    assert pods[0] == pods[1]


def test_the_drill_holds_the_readers_key_and_never_the_writers() -> None:
    docs = yaml.safe_load_all((ROOT / "deploy/backup-copy/drill.yaml").read_text())
    (es,) = [d for d in docs if d and d["kind"] == "ExternalSecret"]
    assert es["metadata"]["namespace"] == "restore-drill"
    assert es["spec"]["secretStoreRef"] == {"kind": "ClusterSecretStore", "name": "backup-copy"}
    assert {d["remoteRef"]["property"] for d in es["spec"]["data"]} == {"bucket", "reader"}
