"""scripts/lib/bucket.sh's bucket_has_backup: whether `cluster.sh up` restores a database
from the bucket, starts it new, or stops (PT-186). weed shell answers a missing path and a
failed call alike, with nothing, so only a listing that answered may say "new database".
On 2026-12-10 one that didn't started prod empty."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUCKET = {
    "/buckets/cnpg-backups": "shop-prod\nshop-staging-rebuilt-202612100318",
    "/buckets/cnpg-backups/shop-prod": "shop-db",
    "/buckets/cnpg-backups/shop-prod/shop-db": "base\nwals",
    "/buckets/cnpg-backups/shop-prod/shop-db/base": "20261210T012517\n20261210T022306",
}


def has_backup(folder: str, bucket: dict[str, str], failing: str = "") -> int:
    """bucket_has_backup's status, with a fake bucket_weed that serves `bucket` (path to
    listing) and answers nothing for `failing`, as a weed shell call that failed does."""
    script = f"""
        set -euo pipefail
        CLUSTER=test
        source "{ROOT}/scripts/lib/bucket.sh"
        sleep() {{ :; }}
        bucket_weed() {{
          local path=${{1#fs.ls }}
          [ "$path" = "$FAILING" ] && return 0
          python3 -c 'import json, sys; print(json.load(sys.stdin).get(sys.argv[1], ""), end="")' \\
            "$path" <<<"$BUCKET_JSON"
        }}
        bucket_has_backup "$1" && echo 0 || echo $?
    """
    result = subprocess.run(
        ["bash", "-c", script, "test", folder],
        env={**os.environ, "BUCKET_JSON": json.dumps(bucket), "FAILING": failing},
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout.strip())


def test_a_folder_with_a_base_backup_restores() -> None:
    assert has_backup("shop-prod/shop-db", BUCKET) == 0


@pytest.mark.parametrize(
    "folder",
    ["shop-staging/shop-db", "shop-prod/other-db"],
    ids=["no namespace folder", "no database folder"],
)
def test_a_folder_that_isnt_there_is_a_new_database(folder: str) -> None:
    assert has_backup(folder, BUCKET) == 1


@pytest.mark.parametrize(
    "failing",
    [
        "/buckets/cnpg-backups",
        "/buckets/cnpg-backups/shop-prod",
        "/buckets/cnpg-backups/shop-prod/shop-db/base",
    ],
)
def test_a_listing_that_didnt_answer_is_never_a_new_database(failing: str) -> None:
    assert has_backup("shop-prod/shop-db", BUCKET, failing=failing) == 2


def test_a_folder_with_wal_and_no_base_backup_stops_up() -> None:
    bucket = {**BUCKET, "/buckets/cnpg-backups/shop-prod/shop-db/base": ""}
    assert has_backup("shop-prod/shop-db", bucket) == 2
