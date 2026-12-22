"""tools/check_bot_ingest.py - the check the Hessenbot developer runs against their ingest.

It must pass against the reference implementation of the bot side over a real socket,
and it must notice a bot that violates the contract.
"""

from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn

import check_bot_ingest
from dabgw.botmock.app import create_bot_app
from dabgw.botmock.core import BotIngest

TOKEN, GATEWAY = "conformance-token", "mh-dab-conf"


class Server:
    def __init__(self, bot: BotIngest) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        config = uvicorn.Config(create_bot_app(bot), host="127.0.0.1", port=self.port, log_level="error")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


def run(url: str, token: str = TOKEN):
    client = check_bot_ingest.Client(url, token, None, 10.0)
    return check_bot_ingest.run(client, GATEWAY, exact=False, limit_bytes=262144)


def test_reference_bot_passes_and_the_check_is_repeatable(contracts, capsys):
    bot = BotIngest(contracts, {TOKEN: GATEWAY})
    with Server(bot) as url:
        first = run(url)
        second = run(url)  # fresh ids: the same bot database can be checked again
    output = capsys.readouterr().out
    assert first.failed == 0 and second.failed == 0, output
    assert first.passed >= 60
    assert bot.count() > 40 and {e["mode"] for e in bot.events()} == {"replay"}  # nothing sendable was stored
    assert bot.last_status(GATEWAY)["software_version"] == "conformance-check"


def test_wrong_credentials_are_reported(contracts, capsys):
    with Server(BotIngest(contracts, {TOKEN: GATEWAY})) as url:
        report = run(url, token="some-other-token")
    assert report.failed > 10
    assert "FAIL" in capsys.readouterr().out


@pytest.mark.parametrize("defect", ["acks_without_storing", "accepts_changed_content", "skips_validation"])
def test_contract_violations_of_a_bot_are_found(contracts, capsys, defect):
    class BrokenBot(BotIngest):
        def ingest(self, token, raw):
            status, body = super().ingest(token, raw)
            if defect == "acks_without_storing" and status == 201:
                body = dict(body, stored=False)
            if defect == "accepts_changed_content" and status == 409:
                return 200, {"event_id": "x", "status": "accepted", "stored": True, "duplicate": True}
            if defect == "skips_validation" and status == 422:
                return 201, {"event_id": "x", "status": "accepted", "stored": True, "duplicate": False}
            return status, body

    with Server(BrokenBot(contracts, {TOKEN: GATEWAY})) as url:
        report = run(url)
    assert report.failed > 0, capsys.readouterr().out


def test_unreachable_bot_is_one_clear_failure(capsys):
    report = run("http://127.0.0.1:9")  # nothing listens on the discard port
    assert report.failed == 1 and "bot reachable" in capsys.readouterr().out
