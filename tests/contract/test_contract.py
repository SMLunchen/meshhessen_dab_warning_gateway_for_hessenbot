"""Contract tests shared with the Hessenbot project.

The JSON Schemas, the examples of the development order and the generated
fixtures under ``contracts/fixtures`` must agree. The same fixtures are meant
to be run against the real Hessenbot ingest once it exists; here they run
against the reference implementation of the bot side.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from dabgw.botmock.app import create_bot_app
from dabgw.botmock.core import BotIngest
from dabgw.contracts import ENVELOPE, INGEST_ACK, PROCESSOR_RESPONSE, RECEIVER_STATUS
from dabgw.decoder.replay import load_fixture, run_fixture

from helpers import Bench

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "contracts" / "fixtures"
TOKEN = "contract-test-token"

# Section 5.3 of the development order, verbatim.
ORDER_EXAMPLE = {
    "schema_version": "1.0",
    "event_id": "1725bb2a-53fc-4324-81d1-e123fb8d592e",
    "gateway_id": "mh-dab-01",
    "event_type": "warning.observed",
    "mode": "replay",
    "observed_at": "2026-12-22T13:45:00Z",
    "time_quality": "synced",
    "alert_id": "45cf35ac-48e0-4b00-bd75-e50143642587",
    "revision": 1,
    "source": {
        "transport": "dab_asa", "channel": "5C", "frequency_hz": 178352000, "ensemble_id": None,
        "ensemble_label": None, "service_id": None, "service_label": "ASA DE", "subchannel_id": None,
        "incident_id": 3, "phase": "trigger", "stage_raw": None, "other_ensemble_id": None,
        "cap_identifier": None, "decoder_name": "fixture", "decoder_version": "1.0",
    },
    "warning": {
        "kind": "alert", "test_status": "test", "authority": None, "headline": "Übungswarnung: Rauchentwicklung",
        "event": "Rauchentwicklung",
        "original_text": "Übung: In Musterstadt kommt es zu Rauchentwicklung. Meiden Sie den Bereich.",
        "text_origin": "other", "content_status": "complete", "description": None, "instruction": None,
        "severity": None, "urgency": None, "certainty": None, "language": "de-DE", "issued_at": None,
        "onset_at": None, "expires_at": None,
        "area": {"description": "Musterstadt", "location_codes": [], "geometry": None, "scope": "unknown",
                 "status": "partial"},
    },
    "reception": {"snr_db": 18.5, "signal_dbfs": None, "frequency_offset_hz": 12, "rf_locked": True,
                  "measurement_at": "2026-12-22T13:45:00Z"},
}  # fmt: skip

ORDER_STATUS_EXAMPLE = {
    "schema_version": "1.0", "gateway_id": "mh-dab-01", "mode": "live", "observed_at": "2026-12-22T13:45:00Z",
    "time_quality": "synced", "sequence": 42, "boot_id": "d693b8c2-f09d-45c1-b9ab-f187208759ae",
    "receiver_state": "receiving", "channel": "5C", "rf_locked": True, "snr_db": 18.5,
    "last_valid_fib_at": "2026-12-22T13:44:59Z", "last_asa_signal_at": "2026-12-22T13:44:55Z",
    "asa_state": "monitoring", "outbox_pending": 0, "software_version": "1.0.0",
}  # fmt: skip

ORDER_PROCESSOR_EXAMPLE = {
    "schema_version": "1.0", "job_id": "9d1c2e0a-7a39-4a51-9f0c-2a4f5b6c7d8e", "input_revision": 1,
    "input_sha256": "a" * 64, "status": "candidate", "method": "extractive_rules",
    "processor_id": "meshhessen-extractor", "processor_version": "0.1.0", "model_id": None, "model_version": None,
    "ruleset_version": "0.1.0", "summary": "Übung: Rauchentwicklung in Musterstadt. Bereich meiden.",
    "summary_utf8_bytes": 56, "language": "de-DE", "incomplete": False, "critical_omissions": [],
    "evidence_spans": [{"start": 7, "end": 75, "label": "HAZARD_ACTION"}],
    "diagnostics": {"runtime_ms": 24, "confidence": None, "notes": []},
}  # fmt: skip


def test_examples_of_the_development_order_validate(contracts):
    assert contracts.errors(ENVELOPE, ORDER_EXAMPLE) == []
    assert contracts.errors(RECEIVER_STATUS, ORDER_STATUS_EXAMPLE) == []
    assert contracts.errors(PROCESSOR_RESPONSE, ORDER_PROCESSOR_EXAMPLE) == []
    assert len(ORDER_PROCESSOR_EXAMPLE["summary"].encode("utf-8")) == ORDER_PROCESSOR_EXAMPLE["summary_utf8_bytes"]
    ack = {"event_id": ORDER_EXAMPLE["event_id"], "status": "accepted", "stored": True, "duplicate": False}
    assert contracts.errors(INGEST_ACK, ack) == []


def test_a_processor_result_may_consist_of_several_messages(contracts):
    # Since 1.1 of the processor interface; optional, so that a result without parts stays valid.
    result = dict(ORDER_PROCESSOR_EXAMPLE, schema_version="1.1", parts=[ORDER_PROCESSOR_EXAMPLE["summary"], "Zweite Nachricht."], parts_needed=2)
    assert contracts.errors(PROCESSOR_RESPONSE, result) == []
    assert contracts.errors(PROCESSOR_RESPONSE, dict(result, parts=[])) == []
    assert contracts.errors(PROCESSOR_RESPONSE, dict(result, parts=["", "x"])) != []
    assert contracts.errors(PROCESSOR_RESPONSE, dict(result, parts=["x"] * 11)) != []
    assert contracts.errors(PROCESSOR_RESPONSE, dict(result, parts_needed=-1)) != []
    # The result travels inside warning.enriched as it is.
    envelope = copy.deepcopy(ORDER_EXAMPLE)
    envelope.update(event_type="warning.enriched", reception=None, processor=dict(result, input_sha256="b" * 64))
    envelope["evidence"] = {**(envelope.get("evidence") or {}), "original_text_sha256": "b" * 64}
    assert contracts.errors(ENVELOPE, envelope) == []


@pytest.mark.parametrize("name,complete,parts", [("two-parts", True, 2), ("incomplete", False, 2)])
def test_published_examples_of_results_in_several_messages_hold_what_the_gateway_promises(contracts, name, complete, parts):
    """contracts/examples: what a receiver gets when a shortened warning needs more than one radio message."""
    original = json.loads((ROOT / "contracts" / "examples" / f"{name}.original.json").read_text(encoding="utf-8"))
    enriched = json.loads((ROOT / "contracts" / "examples" / f"{name}.enriched.json").read_text(encoding="utf-8"))
    assert contracts.errors(ENVELOPE, original) == [] and contracts.errors(ENVELOPE, enriched) == []
    assert enriched["event_type"] == "warning.enriched" and enriched["schema_version"] == "1.0" and enriched["mode"] == "replay"
    # The result belongs to exactly this revision and this text; source and warning are untouched.
    assert (enriched["alert_id"], enriched["revision"]) == (original["alert_id"], original["revision"])
    assert enriched["source"] == original["source"] and enriched["warning"] == original["warning"]
    text = original["warning"]["original_text"]
    result = enriched["processor"]
    assert result["schema_version"] == "1.1" and result["input_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert enriched["evidence"]["original_text_sha256"] == result["input_sha256"]
    # Every message is within the budget, the first one is the summary.
    assert len(result["parts"]) == parts and result["parts"][0] == result["summary"]
    assert all(0 < len(part.encode("utf-8")) <= 180 and part == part.strip() for part in result["parts"])
    assert result["summary_utf8_bytes"] == len(result["summary"].encode("utf-8"))
    assert all(0 <= span["start"] < span["end"] <= len(text) for span in result["evidence_spans"])
    if complete:
        assert result["status"] == "candidate" and not result["incomplete"] and result["critical_omissions"] == []
        assert result["parts_needed"] == len(result["parts"])
    else:
        assert result["status"] == "over_budget" and result["incomplete"] and result["critical_omissions"]
        assert result["parts_needed"] > len(result["parts"])


def change(path: str, value):
    def apply(envelope: dict) -> None:
        target = envelope
        keys = path.split(".")
        for key in keys[:-1]:
            target = target[key]
        if value is KeyError:
            del target[keys[-1]]
        else:
            target[keys[-1]] = value

    return apply


@pytest.mark.parametrize(
    "mutation",
    [
        change("schema_version", "2.0"),
        change("event_id", "not-a-uuid"),
        change("event_type", "warning.send_now"),
        change("mode", "production"),
        change("revision", 0),
        change("revision", "1"),
        change("time_quality", "good"),
        change("observed_at", "22.12.2026 13:45"),
        change("source.transport", "nina"),
        change("source.phase", "all_clear"),
        change("source.stage_raw", 8),
        change("source.incident_id", 16),
        change("source.ensemble_id", "10bc"),
        change("source.decoder_name", KeyError),
        change("warning.kind", "entwarnung"),
        change("warning.test_status", False),
        change("warning.test_status", KeyError),
        change("warning.content_status", "absent"),  # text present but declared absent
        change("warning.text_origin", "none"),  # text present without origin
        change("warning.area", KeyError),
        change("warning.area.status", "exact"),
        change("warning.area.location_codes", ["Hessen"]),
        change("warning.area.geometry", {"type": "Point", "coordinates": [8.6, 50.1]}),
        change("warning.area.geometry", {"type": "Polygon", "coordinates": [[[200, 50], [9, 50], [9, 51], [200, 50]]]}),
        change("warning.language", "deutsch!"),
        change("processor", {"status": "candidate"}),  # a processor block on a non-enrichment event
        change("gateway_id", "x"),
    ],
)
def test_manipulated_envelopes_are_rejected(contracts, mutation):
    """D16: the schema is strict about types, enums, identifiers and consistency."""
    envelope = copy.deepcopy(ORDER_EXAMPLE)
    mutation(envelope)
    assert contracts.errors(ENVELOPE, envelope) != []


def test_unknown_values_are_explicit_null_not_false(contracts):
    envelope = copy.deepcopy(ORDER_EXAMPLE)
    envelope["warning"].update(original_text=None, text_origin="none", content_status="absent", language=None)
    assert contracts.errors(ENVELOPE, envelope) == []
    envelope["warning"]["test_status"] = "unknown"
    assert contracts.errors(ENVELOPE, envelope) == []


def test_additive_properties_are_tolerated_within_v1(contracts):
    envelope = copy.deepcopy(ORDER_EXAMPLE)
    envelope["schema_version"] = "1.1"
    envelope["source"]["future_field"] = "ignored by a 1.0 receiver"
    assert contracts.errors(ENVELOPE, envelope) == []


def test_all_clear_needs_text_and_documented_basis(contracts):
    envelope = copy.deepcopy(ORDER_EXAMPLE)
    envelope["event_type"] = "warning.all_clear"
    assert contracts.errors(ENVELOPE, envelope) != []  # kind is not all_clear, no evidence
    envelope["warning"]["kind"] = "all_clear"
    envelope["evidence"] = {"notes": [], "original_text_sha256": "a" * 64}
    assert contracts.errors(ENVELOPE, envelope) != []  # no documented basis
    envelope["evidence"]["notes"] = ["all_clear_basis: text names the earlier warning 45cf35ac"]
    assert contracts.errors(ENVELOPE, envelope) == []


def test_enrichment_needs_processor_and_text_hash(contracts):
    envelope = copy.deepcopy(ORDER_EXAMPLE)
    envelope["event_type"] = "warning.enriched"
    assert contracts.errors(ENVELOPE, envelope) != []
    envelope["processor"] = copy.deepcopy(ORDER_PROCESSOR_EXAMPLE)
    envelope["evidence"] = {"original_text_sha256": "a" * 64}
    assert contracts.errors(ENVELOPE, envelope) == []


# --------------------------------------------------------------------------- fixtures


def fixture_names() -> list[str]:
    return sorted(p.stem for p in (FIXTURES / "replay").glob("*.jsonl"))


def test_fixture_set_is_complete():
    names = fixture_names()
    assert len(names) >= 7
    assert {p.stem for p in (FIXTURES / "envelopes").glob("*.json")} == set(names)


@pytest.mark.parametrize("name", fixture_names())
def test_replay_fixture_produces_exactly_the_published_envelopes(name, tmp_path, contracts):
    """Same fixture, same result - identifiers and timestamps included (section 4.4)."""
    fixture = load_fixture(FIXTURES / "replay" / f"{name}.jsonl")
    assert fixture.meta["synthetic"] is True
    expected = json.loads((FIXTURES / "envelopes" / f"{name}.json").read_text(encoding="utf-8"))
    from dabgw.clock import DeterministicIds, VirtualClock
    from dabgw.pipeline import Pipeline

    bench = Bench(tmp_path, contracts)
    bench.settings._file["gateway"]["gateway_id"] = "mh-dab-01"  # noqa: SLF001
    bench.settings._rebuild()  # noqa: SLF001
    pipeline = Pipeline(
        bench.db, contracts, bench.settings, VirtualClock(fixture.start_time, "synced"),
        DeterministicIds(fixture.seed), "replay", f"replay:{name}", backend_name="fixture",
        backend_version=fixture.sha256[:12], channel="5C",
    )  # fmt: skip
    run_fixture(fixture, pipeline)
    pipeline.close()
    produced = [json.loads(r["payload"]) for r in bench.db.query("SELECT payload FROM outbox ORDER BY seq")]
    assert produced == expected
    for envelope in produced:
        assert contracts.errors(ENVELOPE, envelope) == []
        assert envelope["mode"] == "replay"
    bench.close()


@pytest.mark.parametrize("name", fixture_names())
def test_published_envelopes_are_accepted_by_the_bot_side(name, contracts):
    envelopes = json.loads((FIXTURES / "envelopes" / f"{name}.json").read_text(encoding="utf-8"))
    bot = BotIngest(contracts, {TOKEN: "mh-dab-01"})
    for envelope in envelopes:
        status, ack = bot.ingest(TOKEN, json.dumps(envelope).encode("utf-8"))
        assert status == 201 and contracts.errors(INGEST_ACK, ack) == []
        assert ack["event_id"] == envelope["event_id"] and ack["duplicate"] is False
    assert bot.count() == len(envelopes) and bot.conflicts() == []


def test_no_fixture_claims_an_all_clear():
    for path in (FIXTURES / "envelopes").glob("*.json"):
        for envelope in json.loads(path.read_text(encoding="utf-8")):
            assert envelope["event_type"] != "warning.all_clear"
            assert envelope["warning"]["kind"] != "all_clear"


# --------------------------------------------------------------------------- bot side over HTTP (section 5.4)


@pytest.fixture
def http_bot(contracts):
    bot = BotIngest(contracts, {TOKEN: "mh-dab-01", "other": "mh-dab-02"})
    with TestClient(create_bot_app(bot)) as client:
        yield bot, client


def post(client, envelope, token=TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/api/v1/warnings/ingest", content=json.dumps(envelope).encode("utf-8"), headers=headers)


def test_response_codes_of_section_5_4(http_bot):
    bot, client = http_bot
    first = post(client, ORDER_EXAMPLE)
    assert first.status_code == 201 and first.json() == {
        "event_id": ORDER_EXAMPLE["event_id"], "status": "accepted", "stored": True, "duplicate": False,
    }  # fmt: skip
    again = post(client, ORDER_EXAMPLE)
    assert again.status_code == 200 and again.json()["duplicate"] is True

    different = copy.deepcopy(ORDER_EXAMPLE)
    different["warning"]["headline"] = "etwas anderes"
    assert post(client, different).status_code == 409  # same event_id, other content

    same_revision = copy.deepcopy(different)
    same_revision["event_id"] = "2725bb2a-53fc-4324-81d1-e123fb8d592e"
    assert post(client, same_revision).status_code == 409  # same revision under another event_id

    assert post(client, ORDER_EXAMPLE, token=None).status_code == 401
    assert post(client, ORDER_EXAMPLE, token="wrong").status_code == 401
    assert post(client, ORDER_EXAMPLE, token="other").status_code == 403  # token of another gateway

    invalid = copy.deepcopy(ORDER_EXAMPLE)
    invalid["event_id"] = "3725bb2a-53fc-4324-81d1-e123fb8d592e"
    invalid["warning"]["test_status"] = "maybe"
    assert post(client, invalid).status_code == 422
    assert client.post("/api/v1/warnings/ingest", content=b"{", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 400

    bot.max_request_bytes = 100
    assert post(client, ORDER_EXAMPLE).status_code == 413
    bot.max_request_bytes = 262144
    bot.faults.statuses, bot.faults.retry_after = [429], 30
    throttled = post(client, ORDER_EXAMPLE)
    assert throttled.status_code == 429 and throttled.headers["retry-after"] == "30"

    assert bot.count() == 1  # exactly one stored event after all of this
    assert len(bot.conflicts()) == 3


def test_newer_revision_and_late_older_revision(http_bot):
    bot, client = http_bot
    second = copy.deepcopy(ORDER_EXAMPLE)
    second.update(event_id="4725bb2a-53fc-4324-81d1-e123fb8d592e", revision=2, event_type="warning.updated")
    assert post(client, second).status_code == 201
    assert post(client, ORDER_EXAMPLE).status_code == 201  # revision 1 arrives late: history, no rollback
    assert [e["revision"] for e in bot.events()] == [2, 1]


def test_enrichment_before_its_original_is_parked(http_bot):
    bot, client = http_bot
    enriched = copy.deepcopy(ORDER_EXAMPLE)
    enriched.update(event_id="5725bb2a-53fc-4324-81d1-e123fb8d592e", event_type="warning.enriched",
                    processor=copy.deepcopy(ORDER_PROCESSOR_EXAMPLE), evidence={"original_text_sha256": "a" * 64})  # fmt: skip
    assert post(client, enriched).status_code == 201
    assert bot.event_rows()[0]["parked"] == 1
    assert post(client, ORDER_EXAMPLE).status_code == 201


def test_receiver_status_endpoint(http_bot):
    bot, client = http_bot
    headers = {"Authorization": f"Bearer {TOKEN}"}
    ok = client.post("/api/v1/warnings/receivers/status", json=ORDER_STATUS_EXAMPLE, headers=headers)
    assert ok.status_code == 200 and bot.last_status("mh-dab-01")["sequence"] == 42
    bad = dict(ORDER_STATUS_EXAMPLE, receiver_state="fine")
    assert client.post("/api/v1/warnings/receivers/status", json=bad, headers=headers).status_code == 422
    assert client.post("/api/v1/warnings/receivers/status", json=ORDER_STATUS_EXAMPLE).status_code == 401
    assert client.get("/api/v1/warnings/health", headers=headers).json()["status"] == "ok"
    assert bot.count() == 0  # a status is never a warning


# --------------------------------------------------------------------------- OpenAPI


@pytest.mark.parametrize("name", ["hessenbot-ingest-v1.yaml", "aux-processor-v1.yaml"])
def test_openapi_documents_reference_the_shared_schemas(name):
    document = yaml.safe_load((ROOT / "contracts" / "openapi" / name).read_text(encoding="utf-8"))
    assert document["openapi"].startswith("3.1")
    assert document["info"]["version"].startswith("1.")
    text = json.dumps(document)
    for ref in __import__("re").findall(r'"\$ref": "(\.\./schema/[^"#]+)', text):
        assert (ROOT / "contracts" / "openapi" / ref).resolve().is_file(), ref
    assert document["paths"]
