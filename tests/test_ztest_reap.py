"""scripts/ztest-reap.py against a stateful fake gh on PATH and a fake Slack on 127.0.0.1 (PT-291).

The script runs from a temporary platform copy whose platform.yaml names a fake org. The fakes
remove what the script deletes, so its second look comes back clean. No network, no Docker.
"""

import copy
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ORG = "fake-org"  # not the real org: the script reads platform.yaml's
NOW = time.time()
HOUR = 3600

FAKE_GH = f"""#!{sys.executable}
import json, sys
from pathlib import Path
state_file = Path(sys.argv[0]).parent / "state.json"
s = json.loads(state_file.read_text())
a = sys.argv[1:]
Path(sys.argv[0]).parent.joinpath("calls").open("a").write(" ".join(a) + "\\n")
if a[:2] == ["repo", "list"]:
    print(json.dumps(s["repos"]))
elif a[:2] == ["pr", "list"]:
    print(json.dumps(s["prs"]))
elif a[0] == "api" and "matching-refs" in a[1]:
    print("\\n".join(s["refs"]))
elif a[0] == "api" and a[1] == "-X":
    ref = "refs/" + a[3].split("/git/refs/")[1]
    s["refs"] = [r for r in s["refs"] if r != ref]
elif a[:2] == ["repo", "view"]:
    name = a[2].split("/")[1]
    print(next(r["template"] for r in s["repos"] if r["name"] == name))
elif a[:2] == ["repo", "delete"] and not s["ignore_deletes"]:
    name = a[2].split("/")[1]
    s["repos"] = [r for r in s["repos"] if r["name"] != name]
elif a[:2] == ["pr", "close"]:
    pr = next(p for p in s["prs"] if str(p["number"]) == a[2])
    s["prs"].remove(pr)
    s["refs"] = [r for r in s["refs"] if r != "refs/heads/" + pr["headRefName"]]
state_file.write_text(json.dumps(s))
"""


class World:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(FAKE_GH)
        (self.bin / "gh").chmod(0o755)
        (tmp / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/ztest-reap.py", tmp / "scripts/ztest-reap.py")
        (tmp / "platform.yaml").write_text(f"github:\n  org: {ORG}\n  repo: platform\n")
        self.state: dict[str, Any] = {"repos": [], "prs": [], "refs": [], "ignore_deletes": False}
        self.channels: list[dict[str, Any]] = []
        self.slack_calls: list[tuple[str, dict[str, Any]]] = []
        self.server = HTTPServer(("127.0.0.1", 0), self.handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def handler(self) -> type[BaseHTTPRequestHandler]:
        world = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def reply(self, out: dict[str, Any]) -> None:
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def channel_out(self, c: dict[str, Any]) -> dict[str, Any]:
                keys = ("id", "name", "created", "is_member")
                return {k: c[k] for k in keys} | {"is_archived": c["archived"]}

            def do_GET(self) -> None:
                """Like Slack, a read method takes its arguments only from the query string."""
                url = urllib.parse.urlsplit(self.path)
                method = url.path.removeprefix("/")
                query = dict(urllib.parse.parse_qsl(url.query))
                assert self.headers["Authorization"] == "Bearer fake-token"
                assert method == "conversations.list", method
                world.slack_calls.append((method, query))
                chans = world.channels
                if query.get("exclude_archived", "").lower() == "true":
                    chans = [c for c in chans if not c["archived"]]
                i = int(query.get("cursor") or 0)
                size = min(int(query.get("limit") or 100), 1)  # one channel a page
                more = i + size < len(chans)
                self.reply(
                    {
                        "ok": True,
                        "channels": [self.channel_out(c) for c in chans[i : i + size]],
                        "response_metadata": {"next_cursor": str(i + size) if more else ""},
                    }
                )

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = self.path.removeprefix("/")
                assert self.headers["Authorization"] == "Bearer fake-token"
                world.slack_calls.append((method, body))
                out: dict[str, Any] = {"ok": True}
                if method == "conversations.list":
                    # Slack ignores a JSON body on a read method: every channel, archived ones
                    # too, on one page, whatever the body asks.
                    out["channels"] = [self.channel_out(c) for c in world.channels]
                    out["response_metadata"] = {"next_cursor": ""}
                else:
                    channel = next(c for c in world.channels if c["id"] == body["channel"])
                    if method == "conversations.join":
                        channel["is_member"] = True
                    elif method == "conversations.archive":
                        assert channel["is_member"], "a bot archives only a channel it is in"
                        channel["archived"] = True
                self.reply(out)

        return Handler

    def repo(self, name: str, hours: float, template: str = f"{ORG}/app-template") -> None:
        created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - hours * HOUR))
        self.state["repos"].append({"name": name, "createdAt": created, "template": template})

    def pr(self, number: int, head: str, hours: float) -> None:
        created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - hours * HOUR))
        self.state["prs"].append({"number": number, "headRefName": head, "createdAt": created})
        self.state["refs"].append(f"refs/heads/{head}")

    def channel(self, name: str, hours: float, member: bool = True) -> None:
        created = int(NOW - hours * HOUR)
        cid = f"C{len(self.channels)}"
        self.channels.append(
            {"id": cid, "name": name, "created": created, "is_member": member, "archived": False}
        )

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        (self.bin / "state.json").write_text(json.dumps(self.state))
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "SLACK_BOT_TOKEN": "fake-token",
            "SLACK_API": f"http://127.0.0.1:{self.server.server_port}",
        }
        done = subprocess.run(
            [sys.executable, str(self.tmp / "scripts/ztest-reap.py"), *args],
            env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.state = json.loads((self.bin / "state.json").read_text())
        return done

    def gh_calls(self) -> list[str]:
        calls = self.bin / "calls"
        return calls.read_text().splitlines() if calls.exists() else []

    def archived(self) -> set[str]:
        return {c["name"] for c in self.channels if c["archived"]}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    w = World(tmp_path)
    yield w
    w.server.shutdown()
    w.server.server_close()


def standing(w: World, app: str, hours: float, pr: int = 11) -> None:
    """An app's repo, platform PR, stray branch and both channels, all `hours` old."""
    w.repo(app, hours)
    w.pr(pr, f"apps-{app}-staging", hours)
    w.state["refs"].append(f"refs/heads/apps-{app}-prod")
    w.channel(f"{app}-alerts-staging", hours)
    w.channel(f"{app}-alerts-prod", hours, member=False)


def bystanders(w: World) -> None:
    w.repo("shop", 50)
    w.pr(12, "apps-shop-staging", 50)
    w.channel("shop-alerts-staging", 50)


def test_app_removes_all_its_things_and_only_its_own(world: World) -> None:
    standing(world, "ztest-20261220-7", 0.1)
    standing(world, "ztest-20261220-8", 0.1)
    world.state["prs"][1]["number"] = 21  # the other app's PR
    bystanders(world)
    done = world.run("--app", "ztest-20261220-7")
    assert done.returncode == 0, done.stderr
    assert {r["name"] for r in world.state["repos"]} == {"ztest-20261220-8", "shop"}
    assert {p["number"] for p in world.state["prs"]} == {21, 12}
    assert "pr close 11 -R fake-org/platform --delete-branch" in world.gh_calls()
    deleted = [c for c in world.gh_calls() if "-X DELETE" in c]
    stray = "apps-ztest-20261220-7-prod"
    assert deleted == [f"api -X DELETE repos/{ORG}/platform/git/refs/heads/{stray}"]
    assert world.archived() == {"ztest-20261220-7-alerts-staging", "ztest-20261220-7-alerts-prod"}
    assert ("conversations.join", {"channel": "C1"}) in world.slack_calls  # prod: not a member


def test_run_removes_every_attempts_app_and_no_other_runs(world: World) -> None:
    """PT-341: a cloud run's teardown, green however much it removed. Attempt 1's repo is gone,
    its channel isn't: a cleanup that failed halfway, run again."""
    run = "52214459467"
    standing(world, f"ztest-20261228-{run}2", 0.1)
    world.channel(f"ztest-20261227-{run}1-alerts-prod", 0.1)
    standing(world, "ztest-20261228-522144594681", 0.1, pr=21)  # the other cloud's, still live
    standing(world, "ztest-20261228-8", 0.1, pr=31)  # the onboarding run's
    done = world.run("--run", run)
    assert done.returncode == 0, done.stderr
    assert {r["name"] for r in world.state["repos"]} == {
        "ztest-20261228-522144594681",
        "ztest-20261228-8",
    }
    assert {p["number"] for p in world.state["prs"]} == {21, 31}
    assert world.archived() == {
        f"ztest-20261228-{run}2-alerts-staging",
        f"ztest-20261228-{run}2-alerts-prod",
        f"ztest-20261227-{run}1-alerts-prod",
    }
    again = world.run("--run", run)
    assert again.returncode == 0, again.stderr


@pytest.mark.parametrize("run", ["", "8", "shop"])
def test_run_refuses_what_is_not_a_run_id(world: World, run: str) -> None:
    """An empty one must not turn the teardown into the reaper."""
    done = world.run("--run", run)
    assert done.returncode != 0
    assert "not a run's ID" in done.stderr
    assert world.gh_calls() == []


def test_app_refuses_a_name_that_is_not_ztest(world: World) -> None:
    done = world.run("--app", "shop")
    assert done.returncode != 0
    assert "only a ztest- app" in done.stderr
    assert world.gh_calls() == []


def test_only_the_workflows_names_are_ztest_apps(world: World) -> None:
    world.repo("ztest-demo", 50)  # made from the template, old, but not a run's name
    done = world.run()
    assert done.returncode == 0, done.stderr
    assert not any(" delete" in c or "pr close" in c or "-X" in c for c in world.gh_calls())
    assert [r["name"] for r in world.state["repos"]] == ["ztest-demo"]
    refused = world.run("--app", "ztest-demo")
    assert refused.returncode != 0
    assert "only a ztest- app" in refused.stderr
    assert [r["name"] for r in world.state["repos"]] == ["ztest-demo"]


def test_reaper_removes_an_app_with_anything_old_and_exits_1(world: World) -> None:
    world.repo("ztest-20261213-6", 5)
    world.channel("ztest-20261213-6-alerts-staging", 0.1)  # young, but its app is old
    standing(world, "ztest-20261214-9", 1)
    done = world.run("--hours", "3")
    assert done.returncode == 1
    assert "teardown didn't happen" in done.stderr
    assert [r["name"] for r in world.state["repos"]] == ["ztest-20261214-9"]
    assert world.archived() == {"ztest-20261213-6-alerts-staging"}
    assert len(world.state["prs"]) == 1


def test_reaper_reaps_an_app_whose_only_leftover_is_a_branch(world: World) -> None:
    world.state["refs"].append("refs/heads/apps-ztest-20261213-6-staging")  # no created-at
    done = world.run()
    assert done.returncode == 1
    assert "teardown didn't happen" in done.stderr
    ref = "apps-ztest-20261213-6-staging"
    assert f"api -X DELETE repos/{ORG}/platform/git/refs/heads/{ref}" in world.gh_calls()
    assert world.state["refs"] == []


def test_reaper_with_nothing_old_removes_nothing(world: World) -> None:
    standing(world, "ztest-20261214-9", 1)
    bystanders(world)
    done = world.run()
    assert done.returncode == 0, done.stderr
    assert not any(" delete" in c or "pr close" in c or "-X" in c for c in world.gh_calls())
    assert world.archived() == set()


def test_dry_run_says_what_it_would_remove_and_removes_nothing(world: World) -> None:
    standing(world, "ztest-20261213-6", 5)
    done = world.run("--dry-run")
    assert done.returncode == 0, done.stderr
    assert "would remove ztest-20261213-6: repo ztest-20261213-6" in done.stdout
    assert "would remove ztest-20261213-6: channel ztest-20261213-6-alerts-prod" in done.stdout
    assert not any(" delete" in c or "pr close" in c or "-X" in c for c in world.gh_calls())
    assert world.archived() == set()
    assert not [m for m, _ in world.slack_calls if m != "conversations.list"]


def test_an_app_not_made_from_the_template_keeps_everything_and_the_others_go(
    world: World,
) -> None:
    standing(world, "ztest-20261213-6", 5, pr=11)
    world.state["repos"][0]["template"] = f"{ORG}/something-else"
    standing(world, "ztest-20261212-5", 5, pr=13)
    done = world.run()
    assert done.returncode != 0
    assert "wasn't made from" in done.stderr
    assert [r["name"] for r in world.state["repos"]] == ["ztest-20261213-6"]
    assert [p["number"] for p in world.state["prs"]] == [11]
    assert world.archived() == {"ztest-20261212-5-alerts-staging", "ztest-20261212-5-alerts-prod"}
    touched = [c for c in world.gh_calls() if " delete" in c or "close" in c or "-X" in c]
    assert not any("ztest-20261213-6" in c or " 11 " in c for c in touched)


def test_something_still_there_after_removal_is_an_error(world: World) -> None:
    standing(world, "ztest-20261214-9", 0.1)
    world.state["ignore_deletes"] = True
    done = world.run("--app", "ztest-20261214-9")
    assert done.returncode != 0
    assert "still there" in done.stderr


def test_a_channel_on_the_second_slack_page_is_found(world: World) -> None:
    world.channel("random", 50)
    world.channel("ztest-20261220-7-alerts-prod", 0.1)
    done = world.run("--app", "ztest-20261220-7")
    assert done.returncode == 0, done.stderr
    assert world.archived() == {"ztest-20261220-7-alerts-prod"}
    lists = [b.get("cursor") for m, b in world.slack_calls if m == "conversations.list"]
    assert lists[:2] == [None, "1"]


def archive(w: World, name: str) -> None:
    next(c for c in w.channels if c["name"] == name)["archived"] = True


def test_app_counts_channels_archived_by_an_earlier_run_as_gone(world: World) -> None:
    """Slack lists archived channels unless asked (in a query string) not to: they are gone."""
    standing(world, "ztest-20261215-1", 0.1)
    archive(world, "ztest-20261215-1-alerts-staging")
    archive(world, "ztest-20261215-1-alerts-prod")
    done = world.run("--app", "ztest-20261215-1")
    assert done.returncode == 0, done.stderr
    assert "still there" not in done.stderr
    assert [r["name"] for r in world.state["repos"]] == []
    assert not [m for m, _ in world.slack_calls if m != "conversations.list"]


def test_reaper_ignores_an_old_archived_channel_and_exits_0(world: World) -> None:
    world.channel("ztest-20261213-6-alerts-staging", 50)
    archive(world, "ztest-20261213-6-alerts-staging")
    done = world.run()
    assert done.returncode == 0, done.stderr
    assert not [m for m, _ in world.slack_calls if m != "conversations.list"]


CLOUDS = [("gke-e2e.yml", "gke"), ("eks-e2e.yml", "eks")]


def _cloud(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
    return loaded


def _named_by(step: dict[str, Any], tmp_path: Path) -> str:
    """The APP a step writes to $GITHUB_ENV or $GITHUB_OUTPUT, run as the runner runs it for
    run 5221445946, attempt 71, with fake gh and uv."""
    values = {"github.run_id": "5221445946", "github.run_attempt": "71"}

    def filled(text: str) -> str:
        return re.sub(r"\$\{\{\s*([\w.]+)\s*\}\}", lambda m: values.get(m[1], "x"), text)

    for tool in ("gh", "uv"):
        (tmp_path / tool).write_text("#!/usr/bin/env bash\n")
        (tmp_path / tool).chmod(0o755)
    written = tmp_path / "written"
    written.write_text("")
    done = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", filled(step["run"])],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "GITHUB_RUN_ID": values["github.run_id"],
            "GITHUB_RUN_ATTEMPT": values["github.run_attempt"],
            "GITHUB_ENV": str(written),
            "GITHUB_OUTPUT": str(written),
            "RUNNER_TEMP": str(tmp_path),
        }
        | {k: filled(str(v)) for k, v in step.get("env", {}).items()},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    names = re.findall(r"^(?:APP|app)=(.*)$", written.read_text(), re.MULTILINE)
    assert len(names) == 1, written.read_text()
    return str(names[0])


@pytest.mark.parametrize(("name", "caller"), CLOUDS)
def test_a_cloud_run_onboards_a_ztest_app_beside_it(name: str, caller: str, tmp_path: Path) -> None:
    """PT-341: a job beside the cloud run, behind the run's own vars gate and
    ZTEST_ONBOARDING (and not on an apps-less dispatch), makes ztest-<date>-<run id><attempt>,
    the name cloud-new-app.sh and the reaper look for, and leaves its platform PR unmerged.
    It has no id-token, and the secrets are its steps' alone."""
    workflow = _cloud(name)
    jobs = workflow["jobs"]
    assert "onboard" in jobs
    job = jobs["onboard"]
    assert job["if"] == (
        f"{jobs[caller]['if']} && vars.ZTEST_ONBOARDING == 'on'"
        " && (github.event_name != 'workflow_dispatch' || inputs.apps)"
    )
    assert "needs" not in job
    assert job["environment"] == "ztest"
    assert job["permissions"] == {"contents": "read"}
    runs = [s.get("run", "").replace("\\\n", " ") for s in job["steps"]]
    assert any(re.search(r"new-app\.py create ", r) for r in runs)
    assert any(re.search(r"new-app\.py staging .*--no-merge", r) for r in runs)
    (naming,) = [s for s in job["steps"] if "ztest-$" in s.get("run", "")]
    app = _named_by(naming, tmp_path)
    assert re.fullmatch(r"ztest-\d{8}-522144594671", app), app
    script = (ROOT / "scripts/ztest-reap.py").read_text()
    pattern = re.search(r'^APP = r"(.+?)"', script, re.MULTILINE)
    assert pattern
    assert re.fullmatch(pattern[1], app)
    handed = str([s.get("env", {}) for s in job["steps"]])
    assert "secrets.ZTEST_GH_TOKEN" in handed
    assert "secrets.SLACK_BOT_TOKEN" in handed
    rest = copy.deepcopy(workflow)
    for other in rest["jobs"].values():
        for step in other.get("steps", []):
            step.pop("env", None)
    assert "secrets." not in str(rest)


@pytest.mark.parametrize(("name", "caller"), CLOUDS)
def test_a_cloud_run_removes_its_ztest_app_whatever_happened(name: str, caller: str) -> None:
    """PT-341: after the onboarding and the cloud run (teardown included), whatever they did,
    unless there was no onboarding. By the run's ID, not a name `onboard` hands over: one that
    died hands over none, and a rerun of this job alone finds an earlier attempt's."""
    jobs = _cloud(name)["jobs"]
    assert "remove" in jobs
    job = jobs["remove"]
    assert job["needs"] == ["onboard", caller]
    assert job["if"] == "always() && needs.onboard.result != 'skipped'"
    assert job["environment"] == "ztest"
    assert job["permissions"] == {"contents": "read"}
    last = job["steps"][-1]
    assert last["run"] == 'uv run --script scripts/ztest-reap.py --run "$GITHUB_RUN_ID"'
    assert last["env"]["GH_TOKEN"] == "${{ secrets.ZTEST_GH_TOKEN }}"  # noqa: S105 (an expression)
    assert last["env"]["SLACK_BOT_TOKEN"] == "${{ secrets.SLACK_BOT_TOKEN }}"  # noqa: S105


def test_the_two_clouds_onboard_and_remove_alike() -> None:
    """PT-341: two copies of the jobs, differing only in the cloud's gate and caller job."""
    gke, eks = (_cloud(name)["jobs"] for name, _ in CLOUDS)
    for job, differs in (("onboard", "if"), ("remove", "needs")):
        assert job in gke
        assert job in eks
        assert {k: v for k, v in gke[job].items() if k != differs} == {
            k: v for k, v in eks[job].items() if k != differs
        }


def test_a_live_cloud_runs_app_is_never_old_enough_to_reap() -> None:
    """PT-341: the app lives while the cloud run does, its run and teardown jobs, which stay
    under the reaper's age limit; onboarding, beside them, ends before the run job would."""
    cloud = _cloud("cloud-run.yml")["jobs"]
    reap = _cloud("ztest-reaper.yml")["jobs"]["reap"]["steps"]
    run = next(s["run"] for s in reap if "ztest-reap.py" in s.get("run", ""))
    hours = re.search(r"--hours (\d+)", run)
    assert hours
    assert cloud["run"]["timeout-minutes"] + cloud["teardown"]["timeout-minutes"] < (
        int(hours[1]) * 60
    )
    for name, _ in CLOUDS:
        onboard = _cloud(name)["jobs"].get("onboard", {})
        assert "timeout-minutes" in onboard, name
        assert onboard["timeout-minutes"] < cloud["run"]["timeout-minutes"], name


def test_the_workflows_are_dormant_scoped_and_clean_up_after_themselves() -> None:
    """PT-291: both skip unless ZTEST_ONBOARDING is on, run in the `ztest` environment, and have
    no PR or push trigger. A live onboarding run times out before the reaper's age limit; the
    token is only ever a step's."""
    flows: dict[str, Any] = {
        name: yaml.safe_load((ROOT / ".github/workflows" / f"{name}.yml").read_text())
        for name in ("onboarding-e2e", "ztest-reaper")
    }
    for flow in flows.values():
        assert not {"pull_request", "push"} & set(flow[True])  # YAML reads `on` as True
        assert "env" not in flow
    onboard = flows["onboarding-e2e"]["jobs"]["onboard"]
    reap = flows["ztest-reaper"]["jobs"]["reap"]
    for job in (onboard, reap):
        assert job["if"] == "vars.ZTEST_ONBOARDING == 'on'"
        assert job["environment"] == "ztest"
        assert "ZTEST_GH_TOKEN" not in str(job.get("env", {}))
        token = {s["env"]["GH_TOKEN"] for s in job["steps"] if "GH_TOKEN" in s.get("env", {})}
        # The PAT, or the run's own token where the PAT has no permission to give (Checks).
        assert token <= {"${{ secrets.ZTEST_GH_TOKEN }}", "${{ github.token }}"}
        assert "${{ secrets.ZTEST_GH_TOKEN }}" in token
    ci_wait = next(s for s in onboard["steps"] if s.get("name") == "The platform PR's ci passes")
    assert ci_wait["env"]["GH_TOKEN"] == "${{ github.token }}"  # noqa: S105 (an expression, not a secret)
    assert onboard["permissions"]["checks"] == "read"
    steps = onboard["steps"]
    assert any("new-app.py staging" in s.get("run", "") and "--no-merge" in s["run"] for s in steps)
    assert steps[-1]["run"] == 'uv run --script scripts/ztest-reap.py --app "$APP"'
    assert steps[-1]["if"].startswith("always()")
    run = next(s["run"] for s in reap["steps"] if "ztest-reap.py" in s.get("run", ""))
    hours = re.search(r"--hours (\d+)", run)
    assert hours
    assert onboard["timeout-minutes"] < int(hours[1]) * 60
