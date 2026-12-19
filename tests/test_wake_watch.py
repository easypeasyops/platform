"""scripts/wake-watch.py: `cluster.sh wake` runs by itself after the laptop slept (PT-306).
A jump of the wall clock past the awake clock runs it once; no jump runs nothing.

The clocks, the cluster, the busy check and the wake are fakes: no Docker or launchd."""

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("wake_watch", ROOT / "scripts/wake-watch.py")
assert _spec
assert _spec.loader
watch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(watch)


class Laptop:
    """The gap between the wall and awake clocks, the cluster's state, and every wake run."""

    def __init__(self, tmp_path: Path) -> None:
        self.state = tmp_path / "wake.json"
        self.wall = 1_000_000.0
        self.awake = 1000.0
        self.cluster = "up"
        self.busy = False
        self.wake_ok = True
        self.wakes = 0

    def wake(self) -> bool:
        self.wakes += 1
        return self.wake_ok

    def tick(self, minutes_slept: float = 0) -> None:
        """A minute awake, after minutes_slept asleep."""
        self.wall += minutes_slept * 60 + 60
        self.awake += 60
        watch.tick(
            self.state,
            self.wall,
            self.awake,
            watch.THRESHOLD,
            lambda: self.cluster,
            lambda: self.busy,
            self.wake,
        )


@pytest.fixture
def laptop(tmp_path: Path) -> Laptop:
    laptop = Laptop(tmp_path)
    laptop.tick()  # the first run only notes the clocks
    return laptop


def test_a_sleep_runs_wake_once(laptop: Laptop) -> None:
    laptop.tick(minutes_slept=30)
    laptop.tick()
    laptop.tick()
    assert laptop.wakes == 1


def test_no_sleep_runs_nothing(laptop: Laptop) -> None:
    for _ in range(5):
        laptop.tick()
    assert laptop.wakes == 0


def test_a_short_sleep_runs_nothing(laptop: Laptop) -> None:
    laptop.tick(minutes_slept=4)
    assert laptop.wakes == 0


def test_the_first_run_runs_nothing(tmp_path: Path) -> None:
    laptop = Laptop(tmp_path)
    laptop.tick()
    assert laptop.wakes == 0


def test_a_restart_runs_nothing(laptop: Laptop) -> None:
    laptop.wall += 3600
    laptop.awake = 30.0  # the awake clock starts again at boot
    laptop.tick()
    laptop.tick()
    assert laptop.wakes == 0


def test_a_cluster_that_is_down_runs_nothing_and_forgets_the_wake(laptop: Laptop) -> None:
    laptop.cluster = "down"
    laptop.tick(minutes_slept=30)
    laptop.cluster = "up"
    laptop.tick()
    assert laptop.wakes == 0


def test_docker_not_answering_waits_for_it(laptop: Laptop) -> None:
    laptop.cluster = "unknown"
    laptop.tick(minutes_slept=30)
    assert laptop.wakes == 0
    laptop.cluster = "up"
    laptop.tick()
    laptop.tick()
    assert laptop.wakes == 1


def test_another_cluster_step_is_waited_for(laptop: Laptop) -> None:
    laptop.busy = True
    laptop.tick(minutes_slept=30)
    laptop.tick()
    assert laptop.wakes == 0
    laptop.busy = False
    laptop.tick()
    laptop.tick()
    assert laptop.wakes == 1


def test_a_failing_wake_is_tried_a_few_times(laptop: Laptop) -> None:
    laptop.wake_ok = False
    laptop.tick(minutes_slept=30)
    for _ in range(5):
        laptop.tick()
    assert laptop.wakes == watch.ATTEMPTS


def test_the_installer_fills_every_placeholder_of_the_plist() -> None:
    plist = (ROOT / "scripts/wake-watch.plist").read_text()
    installer = (ROOT / "scripts/install-wake-watch.sh").read_text()
    placeholders = set(re.findall(r"__[A-Z_]+__", plist))
    assert placeholders == {
        "__UV__",
        "__SCRIPT__",
        "__CLUSTER_SH__",
        "__LOG__",
        "__LABEL__",
        "__PREFIX__",
    }
    for p in placeholders:
        assert f"s|{p}|" in installer


def test_the_installers_dry_run_names_everything_from_the_prefix(tmp_path: Path) -> None:
    """PT-278: another platform.yaml prefix, and only its names in the plist."""
    root = tmp_path / "platform"
    for f in ("scripts/install-wake-watch.sh", "scripts/lib/platform.sh",
              "scripts/wake-watch.plist"):  # fmt: skip
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text((ROOT / f).read_text())
    (root / "platform.yaml").write_text("prefix: acme\n")
    out = subprocess.run(
        ["bash", str(root / "scripts/install-wake-watch.sh"), "--dry-run"],
        capture_output=True, check=True, text=True,
    ).stdout  # fmt: skip
    assert "<string>com.acme.wake</string>" in out
    assert "/.local/share/acme/wake-watch.py" in out
    assert "/Library/Logs/acme/wake.log" in out
    assert f"<string>{root}/scripts/cluster.sh</string>" in out
    assert "easypeasyops" not in out


@pytest.mark.parametrize("damaged", ["", '{"offset": 1', "[]", '{"due": 1}', '{"offset": "x"}'])
def test_a_damaged_state_file_starts_fresh_and_the_next_sleep_still_wakes(
    laptop: Laptop, damaged: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """PT-331: a run cut off mid-write left a file that every later run raised on, so no wake
    ran again until someone removed it. Now it is logged and treated as no state."""
    laptop.state.write_text(damaged)
    laptop.tick()
    assert "damaged" in capsys.readouterr().out
    assert set(json.loads(laptop.state.read_text())) == {"offset", "awake", "due"}
    laptop.tick(minutes_slept=30)
    assert laptop.wakes == 1


def test_the_state_file_is_replaced_never_written_in_place(
    laptop: Laptop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write cut off before the rename leaves the old state whole, not a partial file."""
    before = laptop.state.read_text()

    def cut_off(self: Path, target: Path) -> Path:
        raise OSError("the laptop went to sleep")

    monkeypatch.setattr(Path, "replace", cut_off)
    with pytest.raises(OSError, match="went to sleep"):
        laptop.tick()
    assert laptop.state.read_text() == before
