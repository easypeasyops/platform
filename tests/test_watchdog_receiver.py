"""scripts/watchdog-receiver.py: the laptop's dead man's switch (PT-14). Alertmanager's
Watchdog pings it every minute; 10 minutes of awake time without one, with the cluster up,
raises the alarm once. A laptop sleep and a cluster that is down raise none.

The clocks, the cluster check and the alarm are fakes: no Docker, Slack or launchd."""

import importlib.util
import json
import re
import subprocess
import threading
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/watchdog-receiver.py"
_spec = importlib.util.spec_from_file_location("watchdog_receiver", SCRIPT)
assert _spec
assert _spec.loader
receiver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(receiver)


class Laptop:
    """A fake clock with the laptop's two: the wall clock, and awake time, which a sleep
    stops. Plus the cluster's state and every alarm raised."""

    def __init__(self, tmp_path: Path) -> None:
        self.wall = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
        self.awake = 1000.0
        self.cluster = True
        self.alerts: list[tuple[str, str]] = []
        self.state = tmp_path / "watchdog.json"
        self.watch = receiver.Watch(
            self.state,
            "acme/platform",
            awake=lambda: self.awake,
            wall=lambda: self.wall,
            cluster=lambda: self.cluster,
            alert=lambda title, text: self.alerts.append((title, text)),
        )

    def run(self, minutes: float, pings: bool) -> None:
        """Time passes awake, the receiver checking every 30 s, pinged every minute or not."""
        for step in range(int(minutes * 2)):
            self.wall += timedelta(seconds=30)
            self.awake += 30
            if pings and step % 2:
                self.watch.ping()
            self.watch.check()

    def sleep(self, hours: float) -> None:
        self.wall += timedelta(hours=hours)  # awake time stands still

    def read_state(self) -> dict[str, Any]:
        return dict(json.loads(self.state.read_text()))


@pytest.fixture
def laptop(tmp_path: Path) -> Laptop:
    return Laptop(tmp_path)


def test_pings_keep_it_quiet(laptop: Laptop) -> None:
    laptop.run(minutes=120, pings=True)
    assert laptop.alerts == []


def test_ten_awake_minutes_without_a_ping_raise_the_alarm_once(laptop: Laptop) -> None:
    laptop.run(minutes=5, pings=True)
    laptop.run(minutes=9.5, pings=False)
    assert laptop.alerts == []
    laptop.run(minutes=0.5, pings=False)
    assert [title for title, _ in laptop.alerts] == ["Alerting is down"]
    assert "10 minutes" in laptop.alerts[0][1]
    laptop.run(minutes=60, pings=False)
    assert len(laptop.alerts) == 1, "raised once, not every check"
    assert laptop.read_state()["alarm"] is True


def test_the_next_ping_says_alerting_is_back(laptop: Laptop) -> None:
    laptop.run(minutes=1, pings=True)
    laptop.run(minutes=11, pings=False)
    laptop.run(minutes=1, pings=True)
    assert [title for title, _ in laptop.alerts] == ["Alerting is down", "Alerting is back"]
    assert laptop.read_state()["alarm"] is False


def test_a_laptop_sleep_raises_none(laptop: Laptop) -> None:
    laptop.run(minutes=5, pings=True)
    laptop.sleep(hours=10)
    # On wake the node and its pods restart: a few awake minutes before the pings are back.
    laptop.run(minutes=4, pings=False)
    laptop.run(minutes=30, pings=True)
    assert laptop.alerts == []


def test_a_cluster_that_is_down_raises_none(laptop: Laptop) -> None:
    laptop.run(minutes=5, pings=True)
    laptop.cluster = False  # scripts/cluster.sh down
    laptop.run(minutes=120, pings=False)
    assert laptop.alerts == []
    assert laptop.read_state()["cluster_up"] is False
    # `up` again: however long the platform takes to start, nothing until the first ping...
    laptop.cluster = True
    laptop.run(minutes=40, pings=False)
    assert laptop.alerts == []
    # ...which arms it again.
    laptop.run(minutes=1, pings=True)
    laptop.run(minutes=10, pings=False)
    assert [title for title, _ in laptop.alerts] == ["Alerting is down"]


def test_the_state_file_has_the_last_ping(laptop: Laptop) -> None:
    laptop.run(minutes=3, pings=True)
    last = laptop.wall  # the run ends on a ping
    laptop.run(minutes=2, pings=False)
    state = laptop.read_state()
    assert state["last_ping"] == last.isoformat()
    assert state["checked"] == laptop.wall.isoformat()
    assert state["cluster_up"] is True
    assert state["timeout_seconds"] == 600


@pytest.fixture
def served(laptop: Laptop) -> Iterator[str]:
    httpd = receiver.server(laptop.watch, 0)  # any free port
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/"
    httpd.shutdown()
    httpd.server_close()


def test_alertmanagers_webhook_is_a_ping_and_its_silence_the_alarm(
    laptop: Laptop, served: str
) -> None:
    """The receiver over HTTP, as Alertmanager reaches it: a webhook POST is a ping; when
    the POSTs stop, the alarm. No cluster involved."""
    body = json.dumps({"status": "firing", "alerts": [{"labels": {"alertname": "Watchdog"}}]})
    request = urllib.request.Request(served, data=body.encode(), method="POST")  # noqa: S310
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
        assert response.status == 200
    assert laptop.read_state()["last_ping"] == laptop.wall.isoformat()
    laptop.run(minutes=10, pings=False)
    assert [title for title, _ in laptop.alerts] == ["Alerting is down"]


def test_it_reads_slacks_token_where_cluster_sh_keeps_it() -> None:
    service = subprocess.run(
        ["bash", "-c", 'source scripts/lib/slack.sh; echo "$SLACK_KEYCHAIN_SERVICE"'],
        cwd=ROOT, capture_output=True, check=True, text=True,
    ).stdout.strip()  # fmt: skip
    assert service == receiver.KEYCHAIN_SERVICE


def test_alertmanager_pings_it_every_minute_on_its_port() -> None:
    config = yaml.safe_load((ROOT / "deploy/kind/monitoring-values.yaml").read_text())
    config = config["alertmanager"]["config"]
    route = next(r for r in config["route"]["routes"] if 'alertname = "Watchdog"' in r["matchers"])
    assert route["receiver"] == "watchdog"
    assert route["repeat_interval"] == route["group_interval"] == "1m"
    hook = next(r for r in config["receivers"] if r["name"] == "watchdog")["webhook_configs"][0]
    assert hook["url"] == f"http://host.docker.internal:{receiver.PORT}/"
    assert receiver.TIMEOUT >= 10 * 60, "ten missed pings, not one"


def test_the_installer_fills_every_placeholder_of_the_plist() -> None:
    plist = (ROOT / "scripts/watchdog-receiver.plist").read_text()
    installer = (ROOT / "scripts/install-watchdog-receiver.sh").read_text()
    placeholders = set(re.findall(r"__[A-Z]+__", plist))
    assert placeholders == {
        "__UV__",
        "__SCRIPT__",
        "__REPO__",
        "__LOG__",
        "__LABEL__",
        "__PREFIX__",
    }
    for p in placeholders:
        assert f"s|{p}|" in installer


def test_the_installers_dry_run_names_everything_from_the_prefix(tmp_path: Path) -> None:
    """PT-278: another platform.yaml prefix, and only its names in the plist."""
    root = tmp_path / "platform"
    for f in ("scripts/install-watchdog-receiver.sh", "scripts/lib/platform.sh",
              "scripts/lib/platform-config.sh", "scripts/watchdog-receiver.plist"):  # fmt: skip
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text((ROOT / f).read_text())
    (root / "platform.yaml").write_text("prefix: acme\ngithub:\n  org: acme-org\n  repo: plat\n")
    out = subprocess.run(
        ["bash", str(root / "scripts/install-watchdog-receiver.sh"), "--dry-run"],
        capture_output=True, check=True, text=True,
    ).stdout  # fmt: skip
    assert "<string>com.acme.watchdog-receiver</string>" in out
    assert "/.local/share/acme/watchdog-receiver.py" in out
    assert "/Library/Logs/acme/watchdog-receiver.log" in out
    assert "<string>acme</string>" in out
    assert "<string>acme-org/plat</string>" in out  # --repo (PT-279)
    assert "easypeasyops" not in out
