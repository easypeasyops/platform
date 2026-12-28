"""The databases' copy off the laptop (PT-350): the copy job, its keys and its switch.

The job's script runs here with a fake rclone; what rclone does with the options is not
tested here. The keys are fakes.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_platform import CHART, FROM_PLATFORM_YAML, _render
from tests.test_root_params import _root_params

ROOT = Path(__file__).resolve().parent.parent
MANIFESTS = ROOT / "deploy/backup-copy"
STORE_KEYS = {"bucket", "writer", "reader"}


def _docs(name: str) -> dict[tuple[str, str], dict[str, Any]]:
    docs = [d for d in yaml.safe_load_all((MANIFESTS / name).read_text()) if d]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


def _job() -> dict[str, Any]:
    spec: dict[str, Any] = _docs("copy.yaml")[("CronJob", "backup-copy")]["spec"]
    return spec


def _container() -> dict[str, Any]:
    (container,) = _job()["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    return dict(container)


def _run_job(tmp_path: Path, fail_first: bool = False) -> tuple[int, list[str]]:
    """The job's script with an rclone that logs its arguments; its exit code and the calls."""
    log = tmp_path / "calls"
    stub = tmp_path / "rclone"
    stub.write_text(f'#!/bin/sh\necho "$*" >>{log}\nexit {1 if fail_first else 0}\n')
    stub.chmod(0o755)
    command = _container()["command"]
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "BUCKET": "b"}
    run = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    return run.returncode, log.read_text().splitlines()


def test_a_backups_info_is_copied_last_and_only_if_it_was_there_at_the_start(
    tmp_path: Path,
) -> None:
    """Barman restores from a backup whose backup.info it finds: one copied before its data
    would be a backup that doesn't restore, and be the newest one."""
    code, (data, info) = _run_job(tmp_path)
    assert code == 0
    assert "--filter - backup.info" in data
    assert "--min-age" not in data
    assert "--filter + backup.info --filter - *" in info
    assert "--min-age 20" in info  # the job's start, a time: what came later waits a run
    for call in (data, info):
        assert call.startswith("copy local:cnpg-backups copy:b ")
        assert "--immutable" in call  # another file under a copied name fails the run
        assert "--checksum" in call


def test_no_backup_info_is_copied_after_data_that_failed(tmp_path: Path) -> None:
    code, calls = _run_job(tmp_path, fail_first=True)
    assert code != 0
    assert len(calls) == 1


def test_a_run_the_laptop_slept_through_starts_or_finishes_after_waking() -> None:
    """Deadlines count the sleep (PT-250), and a failed run is gone before KubeJobFailed's 15
    minutes: a missed connection is no news, BackupCopyStale says when it is."""
    spec, job = _job(), _job()["jobTemplate"]["spec"]
    assert spec["concurrencyPolicy"] == "Forbid"
    assert spec["startingDeadlineSeconds"] >= 3000
    assert job["activeDeadlineSeconds"] >= 3 * 3600
    assert job["ttlSecondsAfterFinished"] < 15 * 60


def test_the_copy_job_holds_the_writers_key_and_never_the_readers() -> None:
    es = _docs("copy.yaml")[("ExternalSecret", "backup-copy")]
    assert es["metadata"]["namespace"] == "backups"
    refs = {(d["remoteRef"]["key"], d["remoteRef"]["property"]) for d in es["spec"]["data"]}
    assert refs == {
        ("seaweedfs-s3", "access-key"),
        ("seaweedfs-s3", "secret-key"),
        ("backup-copy", "bucket"),
        ("backup-copy", "writer"),
    }


def test_the_copys_store_is_closed_to_the_apps() -> None:
    """The reader's key opens every database's backups, prod's included. The bucket's own
    store admits every app's namespace, so the copy has one that admits the platform's."""
    docs = _docs("store.yaml")
    store = docs[("ClusterSecretStore", "backup-copy")]["spec"]
    assert store["conditions"] == [{"namespaces": ["backups", "restore-drill"]}]
    account = store["provider"]["kubernetes"]["auth"]["serviceAccount"]["name"]
    assert docs[("RoleBinding", account)]["subjects"] == [
        {"kind": "ServiceAccount", "name": account, "namespace": "secret-store"}
    ]
    assert docs[("Role", account)]["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["secrets"],
            "resourceNames": ["seaweedfs-s3", "backup-copy"],
            "verbs": ["get"],
        }
    ]


def _rules(*sets: str) -> list[str]:
    _render()  # skips without helm
    args = [a for x in ("arch=amd64", *FROM_PLATFORM_YAML, *sets) for a in ("--set", x)]
    out = subprocess.run(
        ["helm", "template", "platform", str(CHART), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d]
    return [d["metadata"]["name"] for d in docs if d["kind"] == "PrometheusRule"]


@pytest.mark.parametrize(
    ("sets", "on"),
    [
        ((), False),
        (("components.backupCopy=true",), True),
        (("components.backupCopy=true", "components.backups=false"), False),
    ],
    ids=["default", "on", "no backups"],
)
def test_the_copy_and_its_alert_are_off_until_switched_on(sets: tuple[str, ...], on: bool) -> None:
    """Without its keys the ExternalSecret could never sync, and the alert would fire for good."""
    assert ("backup-copy" in {a["metadata"]["name"] for a in _render(*sets)}) is on
    assert ("backup-copy" in _rules(*sets)) is on


@pytest.mark.parametrize(
    ("args", "on"),
    [(("false", "false", "true"), True), (("false", "false", "false"), False), (("true",), False)],
    ids=["true", "false", "absent"],
)
def test_the_copy_is_a_parameter_of_the_root_only_where_the_store_has_its_keys(
    tmp_path: Path, args: tuple[str, ...], on: bool
) -> None:
    params = _root_params(tmp_path, *args)
    copy = [p for p in params if "backupCopy" in str(p["name"])]
    assert copy == ([{"name": "components.backupCopy", "value": "true"}] if on else [])


GCLOUD = r"""#!/bin/bash
echo "$*" >>"$STUBS/args"
case "$*" in
  "config get-value project") echo pt-test ;;
  "iam service-accounts keys create "*)
    role=${7#backup-copy-} role=${role%%@*}
    sed "s/ROLE/$role/" "$STUBS/key" >"$5" ;;
esac
"""
KUBECTL = r"""#!/bin/bash
echo "$*" >>"$STUBS/args"
case " $* " in
  *" --from-env-file=/dev/stdin "*) cat >"$STUBS/stored"; echo "kind: Secret" ;;
  *" create "*) echo "kind: Namespace" ;;
  *) cat >/dev/null ;;
esac
"""


def test_the_keys_reach_the_store_from_keychain_and_never_the_screen(tmp_path: Path) -> None:
    """load-backup-copy.sh makes both keys and saves them; every `cluster.sh up` copies them
    into the store. No value in an argument, in the output, or left in a file."""
    (tmp_path / "keychain").mkdir()
    (tmp_path / "tmp").mkdir()
    for name, body in (("gcloud", GCLOUD), ("kubectl", KUBECTL)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    key = {
        "type": "service_account",
        "private_key": "k" * 1700 + "=\nSECRET-ROLE\n",
    }  # a real one's size
    (tmp_path / "key").write_text(json.dumps(key, indent=2))
    env = {
        "PATH": f"{tmp_path}:{ROOT / 'tests/fake-keychain'}:{os.environ['PATH']}",
        "STUBS": str(tmp_path),
        "FAKE_KEYCHAIN": str(tmp_path / "keychain"),
        "TMPDIR": str(tmp_path / "tmp"),
        "USER": "me",
    }
    copy = f"ROOT={ROOT}; source {ROOT}/scripts/lib/app-env.sh; app_envs_to_store kind-shortly"
    said = ""
    for command in ([str(ROOT / "scripts/load-backup-copy.sh")], ["bash", "-c", copy]):
        run = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
        assert run.returncode == 0, run.stderr
        said += run.stdout + run.stderr
    stored = dict(ln.split("=", 1) for ln in (tmp_path / "stored").read_text().splitlines())
    assert set(stored) == STORE_KEYS
    assert stored["bucket"] == "pt-test-backup-copy"
    for role in ("writer", "reader"):
        assert json.loads(stored[role])["private_key"].endswith(f"SECRET-{role}\n")
    assert "SECRET" not in said + (tmp_path / "args").read_text()
    assert list((tmp_path / "tmp").iterdir()) == []
    assert "secret-store/backup-copy" in said


DOCKER = r"""#!/bin/bash
echo "$*" >>"$STUBS/args"
case "$*" in
  exec*) cat "$STUBS/listing" ;;
  *"cat /data/identity/keys"*) echo "AK SECRET-local" ;;
  *rclone*) env | grep ^RCLONE_CONFIG_ >"$STUBS/env" ;;
esac
"""


def _fetch(tmp_path: Path, listing: str) -> subprocess.CompletedProcess[str]:
    gcloud = '#!/bin/sh\ncase "$*" in *token*) echo SECRET-token ;; *) echo pt-test ;; esac\n'
    for name, body in (("gcloud", gcloud), ("docker", DOCKER)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "listing").write_text(listing)
    return subprocess.run(
        [str(ROOT / "scripts/fetch-backup-copy.sh")],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "STUBS": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_new_laptops_bucket_is_filled_from_the_copy_with_the_owners_login(
    tmp_path: Path,
) -> None:
    run = _fetch(tmp_path, listing="")
    assert run.returncode == 0, run.stderr
    args = (tmp_path / "args").read_text()
    # The same rclone as the copy job's.
    assert f"{_container()['image']} copy copy:pt-test-backup-copy local:cnpg-backups" in args
    assert "SECRET-" not in args + run.stdout + run.stderr
    env = dict(ln.split("=", 1) for ln in (tmp_path / "env").read_text().splitlines())
    assert {"SECRET-token", "SECRET-local"} <= set(env.values())
    # Every variable set reaches the container, by name.
    for name in env:
        assert f"-e {name} " in args


def test_a_bucket_that_holds_backups_is_never_filled_from_the_copy(tmp_path: Path) -> None:
    run = _fetch(tmp_path, listing="shortly-prod\n")
    assert run.returncode != 0
    assert "already holds" in run.stderr
    assert "rclone" not in (tmp_path / "args").read_text()
