"""scripts/canary-drill.sh leaves nothing behind when it fails (PT-316).

The drills of a cloud run follow each other whatever the one before did, so a failed canary
drill must not leave its namespace (oncall-drill-canary: a Rollout, its probe Job) for them.
Nothing here reaches a cluster: kubectl, helm and curl are fakes on PATH, in a folder of the
test's; the drill gets as far as waiting for the Rollout, which the fake kubectl fails.
"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_a_failed_canary_drill_deletes_its_namespace(tmp_path: Path) -> None:
    calls = tmp_path / "kubectl-calls"
    (tmp_path / "kubectl").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        'case "$*" in\n'
        '  *" wait rollout/"*) echo "timed out waiting for the condition" >&2; exit 1 ;;\n'
        "esac\n"
    )
    (tmp_path / "helm").write_text("#!/usr/bin/env bash\n")
    (tmp_path / "curl").write_text("#!/usr/bin/env bash\n")
    for tool in ("kubectl", "helm", "curl"):
        (tmp_path / tool).chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/canary-drill.sh"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    made = calls.read_text().splitlines() if calls.exists() else []
    assert run.returncode == 1, run.stderr
    assert "create namespace oncall-drill-canary" in made, run.stderr  # it got that far
    assert any(
        c.split()[:3] == ["delete", "namespace", "oncall-drill-canary"] and "--wait=false" in c
        for c in made
    ), made
