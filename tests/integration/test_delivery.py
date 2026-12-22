"""Outbox and bot hand-over (D07, D08 and the response table of contract section 5.4)."""

from __future__ import annotations

import json

import httpx
import pytest

from dabgw import store
from dabgw.botmock.core import BotIngest
from dabgw.contracts import RECEIVER_STATUS
from dabgw.decoder.scenario import Alert
from dabgw.outbox import OutboxWorker
from dabgw.telemetry import TelemetrySender
from dabgw.transport import HttpTransport, Reply, SimulatedBotTransport
from dabgw.util import register_secret

from helpers import ALERT, SUBCH, Bench, scenario

TOKEN = "s3cr3t-gateway-token"
TEXT = "Rauchentwicklung in Musterstadt. Fenster und Türen geschlossen halten."


class FakeTime:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def alert_scenario(name="d", second_alert=False):
    sc = scenario(name).idle(10).trigger(ALERT, 5)
    sc.dls(TEXT, at=sc.t - 3.0)
    sc.sustain(SUBCH, 6).end(SUBCH).idle(5)
    if second_alert:
        other = Alert(stage=0, iid=9, subchid=SUBCH)
        sc.trigger(other, 5).sustain(SUBCH, 3).end(SUBCH).idle(5)
    return sc


@pytest.fixture
def setup(tmp_path, contracts):
    bench = Bench(tmp_path, contracts).run(alert_scenario(second_alert=True))
    bot = BotIngest(contracts, {TOKEN: "mh-dab-test"})
    clock = FakeTime()
    worker = OutboxWorker(
        bench.db, contracts, lambda: (SimulatedBotTransport(bot, TOKEN), None), monotonic=clock, jitter=lambda: 0.0
    )
    yield bench, bot, worker, clock
    bench.close()


def per_alert(envelopes: list[dict]) -> dict[str, list[dict]]:
    """The contract keeps the order per alert_id; different alerts are delivered in parallel."""
    out: dict[str, list[dict]] = {}
    for envelope in envelopes:
        out.setdefault(envelope["alert_id"], []).append(envelope)
    return out


def states(bench) -> list[str]:
    return [r["state"] for r in bench.db.query("SELECT state FROM outbox ORDER BY seq")]


async def test_events_reach_the_bot_in_order_and_are_acknowledged(setup):
    bench, bot, worker, _ = setup
    assert len(bench.envelopes()) == 6
    delivered = await worker.run_once()
    assert delivered == 6 and set(states(bench)) == {"delivered"}
    received = bot.events()
    assert per_alert(received) == per_alert(bench.envelopes())  # identical content, order kept per alert
    assert len(per_alert(received)) == 2
    assert worker.status()["state"] == "ok"


async def test_ack_does_not_delete_the_original(setup):
    bench, _, worker, _ = setup
    await worker.run_once()
    assert bench.db.scalar("SELECT COUNT(*) FROM alert_revisions") == 6
    assert bench.db.scalar("SELECT COUNT(*) FROM outbox") == 6


async def test_bot_offline_for_24_hours_then_everything_is_delivered_in_order(setup, contracts):
    """D07: nothing is lost, order is kept, and an old warning is not made new."""
    bench, bot, worker, clock = setup
    before = bench.envelopes()
    bot.faults.offline = True
    for _ in range(24 * 120):  # 24 hours in steps of 30 s
        assert await worker.run_once() == 0
        clock.t += 30
    assert set(states(bench)) == {"pending"} and bot.count() == 0
    assert worker.status()["state"] == "unreachable"
    attempts = bench.db.scalar("SELECT COUNT(*) FROM delivery_attempts")
    assert 1000 < attempts < 24 * 120 + 10  # back-off caps at 60 s, no hammering

    # The gateway restarts as well: a new worker only has the database.
    bot.faults.offline = False
    restarted = OutboxWorker(bench.db, contracts, lambda: (SimulatedBotTransport(bot, TOKEN), None))
    assert await restarted.run_once() == 6
    received = bot.events()
    assert per_alert(received) == per_alert(before)
    # Same event ids, same observation times: late delivery does not create validity.
    assert sorted(e["observed_at"] for e in received) == sorted(e["observed_at"] for e in before)
    assert all(e["observed_at"].startswith("2026-12-22T13:4") for e in received)
    assert all(e["mode"] == "replay" for e in received)


async def test_lost_acknowledgement_leads_to_one_stored_event(tmp_path, contracts):
    """D08: the retry uses the same event_id and payload; the bot answers 200 duplicate."""
    bench = Bench(tmp_path, contracts).run(alert_scenario())
    bot = BotIngest(contracts, {TOKEN: "mh-dab-test"})
    clock = FakeTime()
    worker = OutboxWorker(
        bench.db, contracts, lambda: (SimulatedBotTransport(bot, TOKEN), None), monotonic=clock, jitter=lambda: 0.0
    )
    bot.faults.lose_acks = 1
    await worker.run_once()
    assert bot.count() == 1 and states(bench)[0] == "pending"  # stored there, not yet acknowledged here
    clock.t += 5
    await worker.run_once()
    assert set(states(bench)) == {"delivered"} and bot.count() == 4  # one stored event per event_id
    first = bench.db.query("SELECT outcome, http_status FROM delivery_attempts ORDER BY id LIMIT 2")
    assert [r["outcome"] for r in first] == ["unreachable", "delivered"]
    assert first[1]["http_status"] == 200
    assert bot.conflicts() == []


async def test_acknowledgement_for_another_event_is_not_accepted(setup):
    bench, bot, worker, clock = setup
    bot.faults.bad_acks = 1
    await worker.run_once()
    assert states(bench)[0] == "pending"
    row = bench.db.query_one("SELECT last_error FROM outbox ORDER BY seq LIMIT 1")
    assert "another event_id" in row["last_error"]
    clock.t += 5
    await worker.run_once()
    assert set(states(bench)) == {"delivered"}


async def test_schema_rejection_is_a_dead_letter_and_does_not_block_later_events(setup):
    bench, bot, worker, clock = setup
    bot.faults.statuses = [422]
    await worker.run_once()
    clock.t += 5
    await worker.run_once()
    result = states(bench)
    assert result[0] == "dead_letter" and set(result[1:]) == {"delivered"}
    assert bench.db.scalar("SELECT attempts FROM outbox ORDER BY seq LIMIT 1") == 1  # no endless retry
    event_id = bench.db.scalar("SELECT event_id FROM outbox ORDER BY seq LIMIT 1")
    assert worker.requeue(event_id)
    await worker.run_once()
    assert set(states(bench)) == {"delivered"}


async def test_conflict_is_archived_for_manual_clarification(setup):
    bench, bot, worker, clock = setup
    bot.faults.statuses = [409]
    await worker.run_once()
    clock.t += 5
    await worker.run_once()
    assert states(bench)[0] == "conflict"


async def test_request_too_large_is_a_dead_letter(setup):
    bench, bot, worker, _ = setup
    bot.max_request_bytes = 10
    await worker.run_once()
    assert "dead_letter" in states(bench)


async def test_auth_failure_pauses_delivery_and_loses_nothing(tmp_path, contracts):
    bench = Bench(tmp_path, contracts).run(alert_scenario())
    bot = BotIngest(contracts, {"other-token": "mh-dab-test"})
    clock = FakeTime()
    token = {"value": TOKEN}
    worker = OutboxWorker(
        bench.db, contracts, lambda: (SimulatedBotTransport(bot, token["value"]), None), monotonic=clock,
        jitter=lambda: 0.0,
    )  # fmt: skip
    await worker.run_once()
    assert worker.status()["state"] == "auth_error" and set(states(bench)) == {"pending"}
    assert bench.db.scalar("SELECT COUNT(*) FROM delivery_attempts") == 1  # paused, not hammering
    clock.t += 10
    await worker.run_once()
    assert bench.db.scalar("SELECT COUNT(*) FROM delivery_attempts") == 1
    token["value"] = "other-token"  # configuration corrected
    worker.reset_backoff()
    await worker.run_once()
    assert set(states(bench)) == {"delivered"}
    bench.close()


async def test_gateway_id_must_match_the_token(tmp_path, contracts):
    bench = Bench(tmp_path, contracts).run(alert_scenario())
    bot = BotIngest(contracts, {TOKEN: "some-other-gateway"})
    worker = OutboxWorker(bench.db, contracts, lambda: (SimulatedBotTransport(bot, TOKEN), None))
    await worker.run_once()
    assert worker.status()["state"] == "auth_error" and bot.count() == 0
    bench.close()


async def test_retry_after_is_honoured(setup):
    bench, bot, worker, clock = setup
    bot.faults.statuses = [429]
    bot.faults.retry_after = 120
    await worker.run_once()
    head = bench.db.query_one("SELECT event_id, state FROM outbox ORDER BY seq LIMIT 1")
    assert head["state"] == "pending"
    clock.t += 60
    await worker.run_once()
    assert bench.db.scalar("SELECT state FROM outbox WHERE event_id = ?", (head["event_id"],)) == "pending"
    clock.t += 61
    await worker.run_once()
    assert bench.db.scalar("SELECT state FROM outbox WHERE event_id = ?", (head["event_id"],)) == "delivered"


async def test_one_failing_alert_does_not_block_another(tmp_path, contracts):
    bench = Bench(tmp_path, contracts).run(alert_scenario(second_alert=True))
    bot = BotIngest(contracts, {TOKEN: "mh-dab-test"})
    inner = SimulatedBotTransport(bot, TOKEN)
    first_alert = bench.envelopes()[0]["alert_id"]

    class Selective:
        description = "selective"

        async def post(self, path, body):
            if json.loads(body)["alert_id"] == first_alert:
                return Reply(500, "{}")
            return await inner.post(path, body)

        async def get(self, path):
            return await inner.get(path)

        async def close(self):
            return None

    transport = Selective()
    worker = OutboxWorker(bench.db, contracts, lambda: (transport, None), monotonic=FakeTime(), jitter=lambda: 0.0)
    await worker.run_once()
    rows = bench.db.query("SELECT alert_id, state FROM outbox ORDER BY seq")
    assert all(r["state"] == "pending" for r in rows if r["alert_id"] == first_alert)
    assert all(r["state"] == "delivered" for r in rows if r["alert_id"] != first_alert)
    # Within the failing alert the order is kept: only its first event was tried.
    tried = bench.db.query(
        "SELECT DISTINCT o.revision FROM delivery_attempts a JOIN outbox o ON o.event_id = a.event_id"
        " WHERE o.alert_id = ?", (first_alert,),
    )  # fmt: skip
    assert [r["revision"] for r in tried] == [1]
    bench.close()


async def test_disabled_or_misconfigured_target_keeps_everything(tmp_path, contracts):
    bench = Bench(tmp_path, contracts).run(alert_scenario())
    worker = OutboxWorker(bench.db, contracts, lambda: (None, "disabled"))
    assert await worker.run_once() == 0
    assert worker.status()["state"] == "disabled" and set(states(bench)) == {"pending"}
    bench.close()


async def test_token_never_reaches_database_or_logs(tmp_path, contracts, caplog):
    """D16: the bearer token is redacted wherever responses and errors are stored."""
    register_secret(TOKEN)
    bench = Bench(tmp_path, contracts).run(alert_scenario())

    def echo(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(500, text=f"upstream said: Authorization: Bearer {TOKEN} token={TOKEN}")

    transport = HttpTransport("https://bot.invalid", TOKEN, None, 1, 1, httpx_transport=httpx.MockTransport(echo))
    worker = OutboxWorker(bench.db, contracts, lambda: (transport, None), monotonic=FakeTime(), jitter=lambda: 0.0)
    with caplog.at_level("DEBUG"):
        await worker.run_once()
    await transport.close()
    dump = json.dumps(
        [dict(r) for r in bench.db.query("SELECT * FROM delivery_attempts")]
        + [dict(r) for r in bench.db.query("SELECT last_error FROM outbox")]
    )
    assert TOKEN not in dump and "***" in dump
    assert TOKEN not in json.dumps(worker.status())
    assert TOKEN not in caplog.text
    bench.close()


async def test_http_transport_does_not_follow_redirects(contracts):
    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"Location": "https://elsewhere.invalid/steal"})

    transport = HttpTransport("https://bot.invalid", TOKEN, None, 1, 1, httpx_transport=httpx.MockTransport(redirect))
    reply = await transport.post("/api/v1/warnings/ingest", b"{}")
    assert reply.status == 307  # reported, never followed with the token
    await transport.close()


async def test_receiver_status_is_valid_and_replaces_the_previous_one(tmp_path, contracts):
    bench = Bench(tmp_path, contracts)
    bench.run(scenario().rf().idle(20), until=19.5)
    bot = BotIngest(contracts, {TOKEN: "mh-dab-test"})
    sender = TelemetrySender(
        bench.pipeline, contracts, lambda: (SimulatedBotTransport(bot, TOKEN), None), lambda: 0, lambda: 60.0
    )
    assert await sender.send_once() and await sender.send_once()
    status = bot.last_status("mh-dab-test")
    assert contracts.errors(RECEIVER_STATUS, status) == []
    assert status["sequence"] == 2 and status["boot_id"] == bench.pipeline.boot_id
    assert status["receiver_state"] == "receiving" and status["asa_state"] == "monitoring"
    assert status["rf_locked"] is True and status["snr_db"] == 18.5 and status["channel"] == "5C"
    bot.faults.offline = True
    assert not await sender.send_once()  # lossy by design: nothing is queued
    assert store.outbox_counts(bench.db)["pending"] == 0
    bench.close()
