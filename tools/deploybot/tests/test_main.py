import base64
import signal
import threading
from dataclasses import replace
from typing import Any

import pytest
from slack_bolt.request import BoltRequest
from slack_sdk import WebClient
from slack_sdk.web import SlackResponse

import app.main
from app.config import Settings
from tests.test_config import ENV, PEM, PLACEHOLDER

COMMAND = {
    "command": "/aipostit",
    "text": " status ",
    "user_id": "U1",
    "channel_id": "C1",
    "team_id": "T1",
    "response_url": "https://hooks.slack.test/r",
}


class FakeRepo:
    def read_file(self, path: str, ref: str = "main") -> str:
        return '  digest: "sha256:{}" # aipostit v0.5.2\n'.format("a" * 64)

    def dispatch(self, workflow: str, inputs: dict[str, str]) -> None:
        raise AssertionError("status starts nothing")


def test_run_replies_in_the_channel(settings: Settings) -> None:
    said: list[dict[str, Any]] = []
    app.main.run(COMMAND, lambda **kw: said.append(kw), settings, FakeRepo())
    assert said == [
        {
            "text": "*aipostit*: staging runs *v0.5.2*, prod runs *v0.5.2* "
            "(the digests on main, which Argo CD deploys).",
            "response_type": "in_channel",
        }
    ]


def test_a_command_that_breaks_still_gets_a_private_answer(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    class BrokenRepo(FakeRepo):
        def read_file(self, path: str, ref: str = "main") -> str:
            raise ValueError("Could not parse the provided public key.")

    said: list[dict[str, Any]] = []
    app.main.run(COMMAND, lambda **kw: said.append(kw), settings, BrokenRepo())
    assert said == [
        {
            "text": "`/aipostit status` failed: deploybot's log has the error.",
            "response_type": "ephemeral",
        }
    ]
    assert "Could not parse" in caplog.text


def test_the_slash_command_is_acknowledged_and_run(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[dict[str, Any]] = []
    done = threading.Event()

    def fake_run(command: dict[str, Any], *_: object) -> None:
        ran.append(command)
        done.set()

    monkeypatch.setattr(app.main, "run", fake_run)
    # Bolt checks the bot token (auth.test) before the first listener: Slack answers here.
    bot = {"ok": True, "team_id": "T1", "user_id": "UB", "bot_id": "B1"}
    monkeypatch.setattr(
        WebClient,
        "auth_test",
        lambda self, **_: SlackResponse(
            client=self,
            http_verb="POST",
            api_url="",
            req_args={},
            data=bot,
            headers={},
            status_code=200,
        ),
    )
    bolt = app.main.build(settings, FakeRepo(), verify_token=False)
    response = bolt.dispatch(BoltRequest(body=COMMAND, mode="socket_mode"))
    assert response.status == 200  # acknowledged; the listener goes on in Bolt's thread
    assert done.wait(5)
    assert [c["text"] for c in ran] == [" status "]
    # The command is the app's: another app's bot answers /shortly, not /aipostit.
    done.clear()
    bolt = app.main.build(replace(settings, app="shortly"), FakeRepo(), verify_token=False)
    assert bolt.dispatch(BoltRequest(body=COMMAND, mode="socket_mode")).status == 404
    shortly = {**COMMAND, "command": "/shortly"}
    assert bolt.dispatch(BoltRequest(body=shortly, mode="socket_mode")).status == 200
    assert done.wait(5)


@pytest.mark.parametrize("connected", [True, False])
def test_main_connects_with_the_app_token_and_is_ready_only_while_connected(
    connected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    class Client:
        def is_connected(self) -> bool:
            return connected

    class Handler:
        def __init__(self, bolt: object, token: str) -> None:
            self.token = token
            self.client = Client()

        def start(self) -> None:
            started.append(self.token)

    for key, value in {
        "SLACK_APP_TOKEN": "xapp-1",
        "SLACK_BOT_TOKEN": "xoxb-1",
        "SLACK_TEAM_ID": "T1",
        "SLACK_CHANNEL_ID": "C1",
        "GITHUB_APP_CLIENT_ID": "Iv1.x",
        "GITHUB_APP_INSTALLATION_ID": "42",
        "GITHUB_APP_PRIVATE_KEY_BASE64": base64.b64encode(PEM).decode(),
        "ALLOWED_USERS": "U1",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(app.main, "build", lambda settings, repo: object())
    monkeypatch.setattr(app.main, "SocketModeHandler", Handler)
    probes: list[bool] = []
    monkeypatch.setattr(app.main, "serve", lambda connected: probes.append(connected()))
    app.main.main()
    assert probes == [connected]  # the probes answer before the bot blocks on Slack
    assert started == ["xapp-1"]


def test_main_offline_opens_no_connection_and_is_ready(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for key in ENV:
        monkeypatch.setenv(key, PLACEHOLDER)
    monkeypatch.setenv("DEPLOYBOT_OFFLINE", "1")

    def no(*_: object, **__: object) -> None:
        raise AssertionError("offline: no Slack, no GitHub")

    for name in ("build", "SocketModeHandler", "GitHub"):
        monkeypatch.setattr(app.main, name, no)
    probes: list[bool] = []
    monkeypatch.setattr(app.main, "serve", lambda connected: probes.append(connected()))
    paused: list[bool] = []
    monkeypatch.setattr(signal, "pause", lambda: paused.append(True))
    app.main.main()
    assert probes == [True]
    assert paused == [True]
    assert "OFFLINE (DEPLOYBOT_OFFLINE=1)" in caplog.text
