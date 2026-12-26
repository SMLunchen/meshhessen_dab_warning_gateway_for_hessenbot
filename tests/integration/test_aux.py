"""AUX interface (D09, D10): the processor is optional and can never hold up or alter the original."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import processor as reference_processor
from dabgw.auxproc import AuxWorker, build_constraints, build_request, validate_response
from dabgw.contracts import ENVELOPE, PROCESSOR_REQUEST
from dabgw.util import sha256_hex

from helpers import ALERT, SUBCH, Bench, scenario

TEXT = "Rauchentwicklung in Musterstadt. Fenster und Türen geschlossen halten."


def run_alert(bench: Bench, text: str | None = TEXT):
    sc = scenario().idle(10).trigger(ALERT, 5)
    if text:
        sc.dls(text, at=sc.t - 3.0)
    sc.sustain(SUBCH, 6).end(SUBCH).idle(5)
    return bench.run(sc)


def make(tmp_path, contracts, handler, mode="enabled", **overrides):
    bench = Bench(tmp_path, contracts, aux__mode=mode, aux__max_attempts=2, aux__timeout_s=1.0, **overrides)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    counter = {"n": 0}

    def new_id(kind: str) -> str:
        counter["n"] += 1
        return f"00000000-0000-4000-8000-{counter['n']:012d}"

    worker = AuxWorker(bench.db, contracts, bench.settings, new_id, wall=bench.clock.now, client=client)
    bench.pipeline.lifecycle.in_transaction.append(worker.plan)
    return bench, worker


def reference(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=reference_processor.process(json.loads(request.content)))


async def drain(worker: AuxWorker) -> None:
    for _ in range(20):
        await worker.run_once()
        worker._next_try.clear()  # noqa: SLF001 - skip the retry delay in tests


def jobs(bench) -> list[dict]:
    return [dict(r) for r in bench.db.query("SELECT * FROM processor_jobs ORDER BY revision")]


def results(bench) -> list[dict]:
    return [dict(r) for r in bench.db.query("SELECT * FROM processor_results ORDER BY id")]


def enriched(bench) -> list[dict]:
    return [e for e in bench.envelopes() if e["event_type"] == "warning.enriched"]


async def test_disabled_processor_creates_no_jobs(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, reference, mode="disabled")
    run_alert(bench)
    await drain(worker)
    assert jobs(bench) == [] and enriched(bench) == []
    assert len(bench.envelopes()) == 4  # the original flow is complete without AUX
    bench.close()


async def test_valid_candidate_is_forwarded_as_enrichment_of_the_same_revision(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, reference)
    run_alert(bench)
    originals = {e["revision"]: e for e in bench.envelopes()}
    await drain(worker)
    out = enriched(bench)
    assert out, "a valid candidate for the current revision must be forwarded"
    last = out[-1]
    original = originals[last["revision"]]
    assert contracts.errors(ENVELOPE, last) == []
    assert last["alert_id"] == original["alert_id"] and last["event_id"] != original["event_id"]
    # The processor never changes source or warning.
    assert last["source"] == original["source"] and last["warning"] == original["warning"]
    assert last["evidence"]["original_text_sha256"] == sha256_hex(TEXT)
    processor = last["processor"]
    assert processor["input_revision"] == last["revision"] and processor["input_sha256"] == sha256_hex(TEXT)
    assert processor["status"] == "candidate" and processor["summary"] == TEXT
    assert processor["summary_utf8_bytes"] == len(TEXT.encode("utf-8")) <= 180
    # Jobs exist only for revisions whose text is proven complete.
    by_state = {j["revision"]: j["state"] for j in jobs(bench)}
    assert by_state[1] == "skipped" and by_state[2] == "skipped"
    bench.close()


async def test_enrichment_is_stored_after_its_original_in_the_outbox(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, reference)
    run_alert(bench)
    await drain(worker)
    rows = bench.db.query("SELECT event_type, revision FROM outbox ORDER BY seq")
    order = [(r["event_type"], r["revision"]) for r in rows]
    for index, (event_type, revision) in enumerate(order):
        if event_type == "warning.enriched":
            assert any(e != "warning.enriched" and r == revision for e, r in order[:index])
    bench.close()


async def test_shadow_mode_keeps_results_local(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, reference, mode="enabled_shadow")
    run_alert(bench)
    await drain(worker)
    assert enriched(bench) == []
    stored = results(bench)
    assert stored and all(r["disposition"] in ("shadow", "archived_stale") for r in stored)
    assert any(r["summary"] == TEXT for r in stored)
    bench.close()


async def test_no_text_means_no_processor_job(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, reference)
    run_alert(bench, text=None)
    await drain(worker)
    assert all(j["state"] == "skipped" and j["last_error"].startswith("signal_only") for j in jobs(bench))
    assert results(bench) == [] and enriched(bench) == []
    bench.close()


@pytest.mark.parametrize("failure", ["error500", "timeout", "garbage", "refused"])
async def test_broken_processor_does_not_touch_the_original_flow(tmp_path, contracts, failure):
    """D09: original events are in the outbox before the processor is even asked."""

    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "error500":
            return httpx.Response(500, text="boom")
        if failure == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if failure == "refused":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, text="<html>not json</html>")

    bench, worker = make(tmp_path, contracts, handler)
    run_alert(bench)
    before = bench.envelopes()
    assert len(before) == 4 and all(e["event_type"] != "warning.enriched" for e in before)
    await drain(worker)
    assert bench.envelopes() == before  # nothing added, nothing changed
    failed = [j for j in jobs(bench) if j["state"] == "failed"]
    assert failed and all(j["attempts"] <= 2 for j in failed)  # limited retries, visible state
    assert worker.status()["last_error"]
    bench.close()


async def test_slow_processor_does_not_delay_reception(tmp_path, contracts):
    started = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.sleep(0.4)
        return httpx.Response(200, json=reference_processor.process(json.loads(request.content)))

    bench, worker = make(tmp_path, contracts, slow)
    sc = scenario().idle(10).trigger(ALERT, 5)
    sc.dls(TEXT, at=sc.t - 3.0)
    sc.sustain(SUBCH, 6).end(SUBCH).idle(5)
    bench.run(sc)
    task = asyncio.create_task(worker.run_once())
    await started.wait()
    # While the processor is busy, a second alert is received and stored without waiting.
    other = scenario(start=bench.clock.now()).idle(8).trigger(ALERT, 5).sustain(SUBCH, 3).end(SUBCH).idle(3)
    second = Bench(tmp_path, contracts, db=bench.db, seed="second", clock=type(bench.clock)(bench.clock.now(), "synced"))
    second.run(other)
    assert len({e["alert_id"] for e in second.envelopes()}) == 2
    await task
    bench.close()


def tampered(change):
    def handler(request: httpx.Request) -> httpx.Response:
        body = reference_processor.process(json.loads(request.content))
        change(body)
        return httpx.Response(200, json=body)

    return handler


@pytest.mark.parametrize(
    "change,expected",
    [
        (lambda b: b.update(input_sha256="0" * 64), "input_sha256"),
        (lambda b: b.update(input_revision=b["input_revision"] + 1), "input_revision"),
        (lambda b: b.update(job_id="11111111-1111-4111-8111-111111111111"), "job_id"),
        (lambda b: b.update(summary="x" * 400, summary_utf8_bytes=400), "budget"),
        (lambda b: b.update(summary_utf8_bytes=b["summary_utf8_bytes"] - 3), "summary_utf8_bytes"),
        (lambda b: b.update(evidence_spans=[{"start": 0, "end": 9999, "label": "HAZARD"}]), "evidence span"),
        (lambda b: b.update(status="released"), "schema"),
        (lambda b: b.update(incomplete=True), "incomplete"),
        (lambda b: b.pop("evidence_spans"), "schema"),
    ],
)
async def test_invalid_results_are_rejected_and_never_forwarded(tmp_path, contracts, change, expected):
    """D10: wrong hash, over budget, wrong revision, inconsistent fields."""
    bench, worker = make(tmp_path, contracts, tampered(change))
    run_alert(bench)
    await drain(worker)
    assert enriched(bench) == []
    stored = results(bench)
    assert stored and all(r["disposition"] in ("rejected", "archived_stale") for r in stored)
    assert any(expected in r["errors"] for r in stored)
    bench.close()


FIRST = "Rauchentwicklung in Musterstadt: Fenster/Türen zu"
SECOND = "Die Feuerwehr ist im Einsatz. Der Rauch zieht nach Norden."


def in_parts(parts, status="candidate", **more):
    """A processor that answers with several radio messages."""

    def change(body: dict) -> None:
        body.update(status=status, summary=parts[0], summary_utf8_bytes=len(parts[0].encode("utf-8")), parts=list(parts),
                    parts_needed=len(parts), evidence_spans=[], incomplete=False, critical_omissions=[])  # fmt: skip
        body.update(more)

    return tampered(change)


async def test_a_result_of_several_messages_reaches_the_receiver_whole(tmp_path, contracts):
    asked: list[dict] = []
    answer = in_parts([FIRST, SECOND])

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return answer(request)

    bench, worker = make(tmp_path, contracts, handler)
    run_alert(bench)
    await drain(worker)
    # The processor is told how many messages it may use and how many it should aim at.
    assert asked and asked[-1]["constraints"]["max_parts"] == 4 and asked[-1]["constraints"]["target_parts"] == 2
    last = enriched(bench)[-1]
    assert contracts.errors(ENVELOPE, last) == []
    assert last["schema_version"] == "1.0"  # nothing changed for a receiver that does not look at the parts
    assert last["processor"]["parts"] == [FIRST, SECOND] and last["processor"]["summary"] == FIRST
    assert last["processor"]["parts_needed"] == 2 and last["processor"]["status"] == "candidate"
    bench.close()


async def test_more_messages_than_allowed_are_passed_on_as_incomplete_never_as_complete(tmp_path, contracts):
    answer = in_parts([FIRST, SECOND], status="over_budget", parts_needed=6, incomplete=True, critical_omissions=["FREE@[10,20)"])
    bench, worker = make(tmp_path, contracts, answer)
    run_alert(bench)
    await drain(worker)
    processor = enriched(bench)[-1]["processor"]
    assert processor["status"] == "over_budget" and processor["incomplete"] and processor["parts_needed"] == 6
    assert processor["parts"] == [FIRST, SECOND]
    bench.close()


@pytest.mark.parametrize(
    "parts,more,expected",
    [
        ([FIRST, "x" * 181], {}, "part 2 uses 181 bytes"),
        ([FIRST, "ä" * 91], {}, "part 2 uses 182 bytes"),  # counted in bytes, not characters
        ([FIRST, SECOND], {"summary": SECOND, "summary_utf8_bytes": len(SECOND.encode("utf-8"))}, "parts[0] is not the summary"),
        ([FIRST, "a", "b", "c", "d"], {}, "5 parts, 4 allowed"),
        ([FIRST, SECOND], {"parts_needed": 3}, "candidate needs 3 parts and delivers 2"),
        ([FIRST, SECOND + " "], {}, "part 2 has leading or trailing whitespace"),
        ([FIRST, ""], {}, "schema"),
    ],
)
async def test_every_message_of_a_result_is_checked(tmp_path, contracts, parts, more, expected):
    bench, worker = make(tmp_path, contracts, in_parts(parts, **more))
    run_alert(bench)
    await drain(worker)
    assert enriched(bench) == []
    stored = results(bench)
    assert stored and all(r["disposition"] == "rejected" for r in stored)
    assert any(expected in r["errors"] for r in stored), [r["errors"] for r in stored]
    bench.close()


async def test_one_message_is_the_limit_when_the_operator_says_so(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, in_parts([FIRST, SECOND]), aux__max_parts=1, aux__target_parts=1)
    run_alert(bench)
    await drain(worker)
    assert enriched(bench) == [] and any("2 parts, 1 allowed" in r["errors"] for r in results(bench))
    bench.close()


async def test_result_for_an_outdated_revision_is_only_archived(tmp_path, contracts):
    """D10: a late result must not be delivered as the current short text."""
    bench, worker = make(tmp_path, contracts, reference)
    sc = scenario().idle(10).trigger(ALERT, 5)
    sc.dls(TEXT, at=sc.t - 3.0)
    sc.sustain(SUBCH, 6).end(SUBCH).idle(5)
    # Stop right after the End phase produced revision 3 (complete text) and revision 4 (ended).
    bench.run(sc)
    assert [j["state"] for j in jobs(bench) if j["revision"] == 3] == ["superseded"]
    # Force the superseded job to run as if its answer had just arrived.
    with bench.db.write() as conn:
        conn.execute("UPDATE processor_jobs SET state = 'pending' WHERE revision = 3")
        conn.execute("UPDATE processor_jobs SET state = 'skipped' WHERE revision = 4")
    await drain(worker)
    stale = [r for r in results(bench)]
    assert stale and stale[0]["disposition"] == "archived_stale" and stale[0]["valid"] == 1
    assert enriched(bench) == []
    bench.close()


async def test_running_jobs_start_over_after_a_restart(tmp_path, contracts):
    bench, worker = make(tmp_path, contracts, reference)
    run_alert(bench)
    with bench.db.write() as conn:
        conn.execute("UPDATE processor_jobs SET state = 'running' WHERE state = 'pending'")
    restarted = AuxWorker(bench.db, contracts, bench.settings, lambda k: "22222222-2222-4222-8222-222222222222",
                          wall=bench.clock.now, client=httpx.AsyncClient(transport=httpx.MockTransport(reference)))
    assert all(j["state"] != "running" for j in jobs(bench))
    await drain(restarted)
    assert enriched(bench)
    bench.close()


def test_request_matches_the_contract(tmp_path, contracts):
    bench = Bench(tmp_path, contracts)
    run_alert(bench)
    envelope = bench.envelopes()[-1]
    constraints = build_constraints(bench.settings.section("aux"))
    request = build_request("33333333-3333-4333-8333-333333333333", envelope, constraints)
    assert contracts.errors(PROCESSOR_REQUEST, request) == []
    assert "processor" not in request["alert"]
    assert request["input_sha256"] == sha256_hex(TEXT)
    assert constraints == {
        "max_utf8_bytes": 200, "reserved_utf8_bytes": 20, "max_parts": 4, "target_parts": 2, "language": "de-DE",
        "preserve_negations": True, "preserve_conditions": True, "preserve_exceptions": True, "preserve_scope": True,
        "allow_new_facts": False,
    }  # fmt: skip
    assert request["schema_version"] == "1.1"  # the processor interface; the envelope inside stays as it is
    # A target above the maximum is not passed on as such.
    assert build_constraints({**bench.settings.section("aux"), "max_parts": 1, "target_parts": 2})["target_parts"] == 1
    response = reference_processor.process(request)
    assert validate_response(contracts, response, request["job_id"], envelope["revision"], TEXT, constraints) == []
    bench.close()
