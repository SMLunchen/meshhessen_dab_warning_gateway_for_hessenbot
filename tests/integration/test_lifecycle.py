"""State machine acceptance tests (D02 to D06 of the development order).

Each test feeds synthetic FIC data through the real pipeline and checks what
ends up as immutable revision and outbox entry.
"""

from __future__ import annotations

import json

import pytest

from dabgw.contracts import ENVELOPE
from dabgw.decoder.scenario import Alert
from dabgw.fic import encoder as enc
from dabgw.fic.crc import seal_fib

from helpers import ALERT, SID, SUBCH, TEST_ALERT, Bench, scenario

TEXT = "Rauchentwicklung in Musterstadt. Fenster und Türen geschlossen halten."


@pytest.fixture
def bench(tmp_path, contracts):
    b = Bench(tmp_path, contracts)
    yield b
    b.close()


def full_alert(sc, alert=ALERT, text: str | None = TEXT, sustain: int = 6):
    sc.idle(10)
    sc.trigger(alert, seconds=5)
    if text:
        sc.dls(text, at=sc.t - 3.0)
    sc.sustain(alert.subchid, sustain)
    sc.end(alert.subchid)
    sc.idle(5)
    return sc


# --------------------------------------------------------------------------- D02


def test_heartbeat_alone_creates_no_warning(bench):
    bench.run(scenario().idle(40), until=39.5)  # look at the state while the FIC is still flowing
    assert bench.envelopes() == [] and bench.instances() == []
    status = bench.pipeline.status()
    assert status["asa_state"] == "monitoring" and status["receiver_state"] == "receiving"
    assert status["ensemble_id"] == "10BC" and status["ensemble_label"] == "TEST ENSEMBLE"
    assert status["tracker"]["heartbeats"] >= 39


def test_complete_alert_lifecycle(bench, contracts):
    bench.run(full_alert(scenario()))
    envelopes = bench.envelopes()
    assert [e["event_type"] for e in envelopes] == [
        "warning.observed",
        "warning.updated",
        "warning.updated",
        "warning.transmission_ended",
    ]
    assert [e["revision"] for e in envelopes] == [1, 2, 3, 4]
    assert len({e["alert_id"] for e in envelopes}) == 1 and len({e["event_id"] for e in envelopes}) == 4
    for envelope in envelopes:
        assert contracts.errors(ENVELOPE, envelope) == []
        assert envelope["mode"] == "replay" and envelope["gateway_id"] == "mh-dab-test"

    first = envelopes[0]
    assert first["source"] | {} == first["source"]
    assert first["source"]["ensemble_id"] == "10BC" and first["source"]["ecc"] == "E0"
    assert first["source"]["service_id"] == "D001" and first["source"]["service_label"] == "ASA TEST"
    assert first["source"]["subchannel_id"] == SUBCH and first["source"]["incident_id"] == 3
    assert first["source"]["phase"] == "trigger" and first["source"]["stage_raw"] == 0
    assert first["source"]["cap_identifier"] is None
    assert first["warning"]["kind"] == "alert" and first["warning"]["test_status"] == "actual"
    # First event: signalling only, nothing invented.
    assert first["warning"]["original_text"] is None
    assert first["warning"]["text_origin"] == "none" and first["warning"]["content_status"] == "absent"
    area = first["warning"]["area"]
    assert area["location_codes"] == ["Z1:92C"] and area["scope"] == "coded" and area["status"] == "known"
    assert area["geometry"]["type"] == "MultiPolygon"

    # Text received later: update, still not proven complete while the message runs.
    assert envelopes[1]["warning"]["original_text"] == TEXT
    assert envelopes[1]["warning"]["text_origin"] == "dls" and envelopes[1]["warning"]["content_status"] == "partial"
    assert envelopes[1]["warning"]["language"] == "de"
    # With the End phase every label between Trigger and End is there.
    assert envelopes[2]["warning"]["content_status"] == "complete"
    assert envelopes[2]["evidence"]["original_text_sha256"] is not None

    ended = envelopes[3]
    assert ended["source"]["phase"] == "end"
    assert ended["warning"]["kind"] == "alert"  # stays the last official content, not an all-clear
    assert ended["warning"]["original_text"] == TEXT
    assert "transmission_ended_is_not_an_all_clear" in ended["evidence"]["notes"]


def test_test_stage_is_reported_as_test(bench):
    bench.run(full_alert(scenario(), alert=TEST_ALERT, text=None))
    envelopes = bench.envelopes()
    assert envelopes and all(e["warning"]["test_status"] == "test" for e in envelopes)
    assert envelopes[0]["source"]["stage_raw"] == 7
    area = envelopes[0]["warning"]["area"]
    assert area["scope"] == "ensemble" and area["status"] == "known"
    assert area["location_codes"] == [] and area["geometry"] is None


def test_alert_set_over_four_figs_is_assembled(bench):
    codes = [(f"Z1:9{i:X}{j:X}", 0x00FF) for i in range(4) for j in range(4)]
    alert = Alert(stage=0, iid=1, subchid=SUBCH, codes=codes)
    bench.run(scenario().idle(10).trigger(alert, 5).sustain(SUBCH, 3).end(SUBCH).idle(3))
    first = bench.envelopes()[0]
    assert len(first["warning"]["area"]["location_codes"]) == 16 * 8
    assert first["warning"]["area"]["status"] == "known"
    assert bench.pipeline.tracker.stats.alert_sets_complete > 0


def test_pre_trigger_is_not_published_until_trigger(bench):
    sc = scenario().idle(10).pre_trigger(ALERT, seconds=3)
    bench.run(sc)
    assert bench.envelopes() == []
    inst = bench.instances()
    assert len(inst) == 1 and inst[0]["state"] in ("pre_trigger", "discarded") and inst[0]["published"] == 0


def test_pre_trigger_then_trigger_is_one_instance(bench):
    sc = scenario().idle(10).pre_trigger(ALERT, seconds=3).trigger(ALERT, 5).sustain(SUBCH, 3).end(SUBCH).idle(3)
    bench.run(sc)
    assert bench.events() == ["warning.observed", "warning.transmission_ended"]
    assert len(bench.instances()) == 1


def test_pre_trigger_without_trigger_is_discarded(bench):
    bench.run(scenario().idle(10).pre_trigger(ALERT, seconds=3).idle(40))
    assert bench.envelopes() == []
    assert bench.instances()[0]["state"] == "discarded"


def test_other_ensemble_reference_has_no_text_and_no_end_event(bench):
    oe = Alert(stage=0, iid=4, other_eid=0x1234, codes=[("Z1:92", None)])
    bench.run(scenario().idle(10).trigger(oe, 6).idle(30))
    envelopes = bench.envelopes()
    assert [e["event_type"] for e in envelopes] == ["warning.observed"]
    source = envelopes[0]["source"]
    assert source["other_ensemble_id"] == "1234" and source["subchannel_id"] is None and source["service_id"] is None
    assert envelopes[0]["warning"]["original_text"] is None
    assert any(n.startswith("other_ensemble_reference") for n in envelopes[0]["evidence"]["notes"])
    assert bench.instances()[0]["state"] == "lapsed"


def test_own_and_other_ensemble_alerts_are_separate_instances(bench):
    oe = Alert(stage=0, iid=4, other_eid=0x1234)
    sc = scenario().idle(10).trigger([ALERT, oe], 5).sustain(SUBCH, 3).end(SUBCH).idle(5)
    bench.run(sc)
    instances = bench.instances()
    assert sorted(i["scope"] for i in instances) == ["oe", "te"]


# --------------------------------------------------------------------------- D03


def test_repeated_figs_do_not_create_revisions(bench):
    bench.run(scenario().idle(10).trigger(ALERT, seconds=20, rate=8).sustain(SUBCH, 60).end(SUBCH).idle(3))
    assert bench.events() == ["warning.observed", "warning.transmission_ended"]
    frames = bench.db.query("SELECT seen_count FROM raw_frames WHERE alert_key != ''")
    assert sum(r["seen_count"] for r in frames) > 100  # every repetition is counted, none is a revision


def test_incident_id_reuse_creates_new_instance(bench):
    sc = scenario()
    full_alert(sc, text=None)
    full_alert(sc, text=None)  # same IId, Stage and SubChId again: a new alert message
    bench.run(sc)
    assert bench.events() == ["warning.observed", "warning.transmission_ended"] * 2
    instances = bench.instances()
    assert len(instances) == 2 and instances[0]["incident_id"] == instances[1]["incident_id"] == 3


def test_new_trigger_without_end_supersedes_running_alert(bench):
    update = Alert(stage=1, iid=3, subchid=SUBCH, codes=[("Z1:92C", None)])
    sc = scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 5).trigger(update, 5).sustain(SUBCH, 3).end(SUBCH).idle(3)
    bench.run(sc)
    envelopes = bench.envelopes()
    assert [e["event_type"] for e in envelopes] == [
        "warning.observed", "warning.transmission_ended", "warning.observed", "warning.transmission_ended",
    ]  # fmt: skip
    assert envelopes[1]["source"]["phase"] == "unknown"  # End phase of the first message was not observed
    assert any(n.startswith("end_phase_not_observed") for n in envelopes[1]["evidence"]["notes"])
    assert envelopes[2]["warning"]["kind"] == "update" and envelopes[2]["alert_id"] != envelopes[0]["alert_id"]


def test_restart_during_alert_continues_the_instance(tmp_path, contracts):
    sc = scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 30).end(SUBCH).idle(5)
    first = Bench(tmp_path, contracts, seed="boot1").run(sc, until=25.0)
    assert first.events() == ["warning.observed"]
    first.pipeline.lifecycle.flush()
    # Hard stop: no clean shutdown, the next process only has the database.
    second = Bench(tmp_path, contracts, db=first.db, seed="boot2", clock=first.clock).run(sc, start_at=25.0)
    envelopes = second.envelopes()
    assert [e["event_type"] for e in envelopes] == ["warning.observed", "warning.transmission_ended"]
    assert envelopes[0]["alert_id"] == envelopes[1]["alert_id"] and envelopes[1]["revision"] == 2
    assert len(second.instances()) == 1
    second.close()


def test_restart_after_long_gap_does_not_merge(tmp_path, contracts):
    before = scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 10)
    first = Bench(tmp_path, contracts, seed="boot1").run(before)
    first.pipeline.lifecycle.flush()
    later = scenario(start=first.clock.now()).gap(1200).sustain(SUBCH, 5).end(SUBCH).idle(3)
    clock = type(first.clock)(first.clock.now(), "synced")
    second = Bench(tmp_path, contracts, db=first.db, seed="boot2", clock=clock).run(later)
    instances = second.instances()
    assert len(instances) == 2
    assert instances[0]["state"] == "lapsed" and "end_not_observed" in instances[0]["flags"]
    assert "association_uncertain" in instances[1]["flags"]
    new = [e for e in second.envelopes() if e["alert_id"] == instances[1]["alert_id"]]
    assert any(n.startswith("possible_continuation_of:") for n in new[0]["evidence"]["notes"])
    assert new[0]["warning"]["test_status"] == "unknown" and new[0]["warning"]["kind"] == "unknown"
    second.close()


def test_restart_then_heartbeat_closes_open_instance_with_inferred_end(tmp_path, contracts):
    first = Bench(tmp_path, contracts, seed="boot1").run(scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 5))
    first.pipeline.lifecycle.flush()
    clock = type(first.clock)(first.clock.now(), "synced")
    second = Bench(tmp_path, contracts, db=first.db, seed="boot2", clock=clock)
    second.run(scenario(start=clock.now()).gap(60).idle(10))
    envelopes = second.envelopes()
    assert [e["event_type"] for e in envelopes] == ["warning.observed", "warning.transmission_ended"]
    assert envelopes[1]["source"]["phase"] == "unknown"
    assert envelopes[1]["alert_id"] == envelopes[0]["alert_id"]
    second.close()


# --------------------------------------------------------------------------- D04


def test_text_missing_then_later(bench):
    sc = scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 20)
    sc.dls(TEXT, at=sc.t - 5.0)
    sc.sustain(SUBCH, 10).end(SUBCH).idle(3)
    bench.run(sc)
    envelopes = bench.envelopes()
    assert envelopes[0]["warning"]["original_text"] is None
    assert envelopes[0]["evidence"]["original_text_sha256"] is None
    updated = envelopes[1]
    assert updated["event_type"] == "warning.updated" and updated["revision"] == 2
    assert updated["alert_id"] == envelopes[0]["alert_id"] and updated["event_id"] != envelopes[0]["event_id"]
    assert updated["warning"]["original_text"] == TEXT


def test_signal_without_any_text_stays_textless(bench):
    bench.run(full_alert(scenario(), text=None))
    assert all(e["warning"]["original_text"] is None for e in bench.envelopes())
    assert all(e["warning"]["content_status"] == "absent" for e in bench.envelopes())


def test_programme_label_from_before_the_alert_is_not_warning_text(bench):
    sc = scenario()
    sc.dls("Sie hoeren das Testprogramm", at=1.0)
    sc.idle(15).trigger(ALERT, 5)
    sc.dls("Sie hoeren das Testprogramm", at=sc.t - 4.0)  # still the programme label
    sc.dls(TEXT, at=sc.t - 2.0)
    sc.sustain(SUBCH, 5).end(SUBCH).idle(3)
    bench.run(sc)
    texts = [e["warning"]["original_text"] for e in bench.envelopes()]
    assert texts[0] is None and texts[-1] == TEXT
    assert all(t in (None, TEXT) for t in texts)


def test_label_of_another_service_is_ignored(tmp_path, contracts):
    b = Bench(tmp_path, contracts)
    sc = scenario(services={SID: ("ASA TEST", SUBCH), 0xD210: ("OTHER", 17)})
    sc.idle(10).trigger(ALERT, 5)
    sc.dls("Verkehrsfunk: Stau auf der A5", sid=0xD210, at=sc.t - 2.0)
    sc.sustain(SUBCH, 5).end(SUBCH).idle(3)
    b.run(sc)
    assert all(e["warning"]["original_text"] is None for e in b.envelopes())
    b.close()


def test_multi_label_text_is_assembled_in_order(bench):
    parts = ["Teil eins der Warnung.", "Teil zwei der Warnung.", "Teil drei der Warnung."]
    sc = scenario().idle(10).trigger(ALERT, 5)
    for i, part in enumerate(parts * 2):  # the carousel runs twice
        sc.dls(part, at=sc.t - 4.5 + i * 0.5)
    sc.sustain(SUBCH, 10).end(SUBCH).idle(3)
    bench.run(sc)
    final = bench.envelopes()[-1]["warning"]
    assert final["original_text"] == "\n".join(parts) and final["content_status"] == "complete"


def test_journaline_text_is_marked_as_temporal_association(bench):
    sc = scenario()
    sc.journaline([{"object_id": 1, "type": 3, "title": "Nachrichten", "body": ""}], at=2.0)
    sc.idle(10).trigger(ALERT, 5)
    sc.journaline(
        [
            {"object_id": 1, "type": 3, "title": "Nachrichten", "body": ""},
            {"object_id": 7, "type": 2, "title": "Warnung Musterstadt", "body": TEXT},
        ],
        at=sc.t - 2.0,
    )
    sc.sustain(SUBCH, 10).end(SUBCH).idle(3)
    bench.run(sc)
    final = bench.envelopes()[-1]
    warning = final["warning"]
    assert warning["text_origin"] == "journaline" and warning["headline"] == "Warnung Musterstadt"
    assert warning["original_text"] == f"Warnung Musterstadt\n{TEXT}"
    assert warning["content_status"] == "unknown"  # no normative link: never "complete" by default
    assert any(n.startswith("journaline_association") for n in final["evidence"]["notes"])


def test_text_marked_as_test_conflicts_with_actual_signalling(bench):
    bench.run(full_alert(scenario(), text="Probewarnung. Es besteht keine Gefahr."))
    last = bench.envelopes()[-1]
    assert last["warning"]["test_status"] == "unknown"
    assert any(n.startswith("test_status_conflict") for n in last["evidence"]["notes"])


def test_negated_test_wording_does_not_downgrade(bench):
    bench.run(full_alert(scenario(), text="Dies ist keine Übung. Verlassen Sie das Gebiet."))
    assert bench.envelopes()[-1]["warning"]["test_status"] == "actual"


# --------------------------------------------------------------------------- D05


def test_end_phase_is_not_an_all_clear(bench):
    bench.run(full_alert(scenario()))
    assert "warning.all_clear" not in bench.events()
    assert all(e["warning"]["kind"] != "all_clear" for e in bench.envelopes())


def test_reception_loss_creates_no_event_and_keeps_alert_open(bench):
    bench.run(scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 5).gap(600))
    assert bench.events() == ["warning.observed"]
    assert bench.instances()[0]["state"] == "active"
    status = bench.pipeline.status()
    assert status["receiver_state"] == "no_signal"
    assert status["asa_state"] == "unknown"  # not "monitoring": absence of alarm cannot be claimed


def test_heartbeat_after_reception_gap_ends_with_inferred_end(bench):
    bench.run(scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 5).gap(120).idle(10))
    envelopes = bench.envelopes()
    assert [e["event_type"] for e in envelopes] == ["warning.observed", "warning.transmission_ended"]
    assert envelopes[1]["source"]["phase"] == "unknown"
    assert "warning.all_clear" not in bench.events()


def test_text_with_all_clear_wording_is_only_annotated(bench):
    update = Alert(stage=1, iid=3, subchid=SUBCH)
    bench.run(full_alert(scenario(), alert=update, text="Entwarnung: Die Gefahr ist vorüber."))
    last = bench.envelopes()[-1]
    assert last["warning"]["kind"] == "update" and "warning.all_clear" not in bench.events()
    assert any(n.startswith("content_hint:all_clear_wording") for n in last["evidence"]["notes"])


# --------------------------------------------------------------------------- D06


def test_single_unconfirmed_trigger_is_ignored(bench):
    sc = scenario().idle(10)
    sc.raw(ALERT.figs(last=True, pd=0))  # one stray alert set, never repeated
    sc.idle(20)
    bench.run(sc)
    assert bench.envelopes() == [] and bench.instances() == []
    assert bench.pipeline.tracker.stats.unconfirmed_dropped >= 1


def test_fib_with_bad_crc_never_triggers(bench):
    sc = scenario().idle(10)
    for fig in ALERT.figs(last=True, pd=0) * 6:
        fib = bytearray(seal_fib(fig))
        fib[30] ^= 0xFF  # CRC broken
        sc.events.append({"t": sc.t - 0.5, "type": "fib", "hex": bytes(fib).hex()})
    sc.idle(10)
    bench.run(sc)
    assert bench.envelopes() == []
    assert bench.pipeline.fic.fib_crc_failed == 6


def test_malformed_fig015_is_logged_and_ignored(bench):
    sc = scenario().idle(10)
    for _ in range(6):
        sc.raw([enc.fig0(15, bytes([0b01_000101]))])  # trigger form without status field
    sc.idle(5)
    bench.run(sc)
    assert bench.envelopes() == []
    assert bench.pipeline.fic.fig015_rejected == 6
    assert bench.decoder_events("signalling_anomaly")


def test_incomplete_alert_set_is_published_as_partial_area(bench):
    codes = [(f"Z1:9{i:X}{j:X}", 0x00FF) for i in range(4) for j in range(4)]
    alert = Alert(stage=0, iid=1, subchid=SUBCH, codes=codes)
    sc = scenario().idle(10)
    for _ in range(6):  # the last instance of the set never arrives
        figs = alert.figs(last=True, pd=0)[:-1]
        sc._second([(0.05 + k / 4, figs) for k in range(4)])
    sc.sustain(SUBCH, 3).end(SUBCH).idle(3)
    bench.run(sc)
    first = bench.envelopes()[0]
    assert first["warning"]["area"]["status"] == "partial" and first["warning"]["area"]["scope"] == "coded"
    assert 0 < len(first["warning"]["area"]["location_codes"]) < 16 * 8


def test_sustain_without_trigger_is_unknown_not_actual(bench):
    bench.run(scenario().idle(5).sustain(SUBCH, 10).end(SUBCH).idle(3))
    first = bench.envelopes()[0]
    assert first["warning"]["test_status"] == "unknown" and first["warning"]["kind"] == "unknown"
    assert first["source"]["stage_raw"] is None and first["source"]["incident_id"] is None
    assert first["warning"]["area"] == {
        "description": None, "location_codes": [], "geometry": None, "scope": "unknown", "status": "unknown",
    }  # fmt: skip


def test_revisions_are_immutable(bench):
    bench.run(full_alert(scenario()))
    with pytest.raises(Exception, match="immutable"):
        with bench.db.write() as conn:
            conn.execute("UPDATE alert_revisions SET original_text = 'x'")
    with pytest.raises(Exception, match="retention"):
        with bench.db.write() as conn:
            conn.execute("DELETE FROM alert_revisions")
    stored = bench.db.query("SELECT envelope, envelope_sha256 FROM alert_revisions ORDER BY revision")
    sent = bench.db.query("SELECT payload, payload_sha256 FROM outbox ORDER BY seq")
    assert [r["envelope"] for r in stored] == [r["payload"] for r in sent]
    assert json.loads(stored[0]["envelope"])["revision"] == 1


def test_same_fixture_gives_identical_results(tmp_path, contracts):
    sc = full_alert(scenario("determinism"))
    a = Bench(tmp_path / "a", contracts, seed="same").run(sc)
    b = Bench(tmp_path / "b", contracts, seed="same").run(sc)
    assert a.envelopes() == b.envelopes() and len(a.envelopes()) == 4
    a.close()
    b.close()


# --------------------------------------------------------------------------- field findings (first live reception)


def outbox_states(bench) -> list[tuple[str, str | None]]:
    return [(r["state"], r["last_error"]) for r in bench.db.query("SELECT state, last_error FROM outbox ORDER BY seq")]


def test_implausible_decoder_measurement_never_blocks_a_warning(bench):
    """Seen live: the decoder reported a gain of 125 dB and every event was rejected locally."""
    sc = scenario().idle(5).rf(snr_db=18.0, frequency_offset_hz=1740.0, gain_db=125.0)
    bench.run(full_alert(sc, text=None))
    envelopes = bench.envelopes()
    assert [e["event_type"] for e in envelopes] == ["warning.observed", "warning.transmission_ended"]
    assert all(state == "pending" and error is None for state, error in outbox_states(bench))
    assert envelopes[0]["reception"]["gain_db"] is None
    assert envelopes[0]["reception"]["snr_db"] == 18.0  # the plausible values stay
    assert bench.pipeline.backend["implausible"] == ["gain_db=125.0"]


def test_invalid_reception_block_is_left_out_instead_of_rejecting_the_event(bench, contracts):
    """Whatever goes wrong in the diagnostic figures: the warning itself is handed over."""
    bench.pipeline.lifecycle.receiver.reception = lambda: {"snr_db": "strong", "rf_locked": "yes"}
    bench.run(full_alert(scenario(), text=None))
    envelopes = bench.envelopes()
    assert len(envelopes) == 2 and all(e["reception"] is None for e in envelopes)
    assert all(any(n.startswith("reception_omitted") for n in e["evidence"]["notes"]) for e in envelopes)
    assert all(state == "pending" for state, _error in outbox_states(bench))
    assert all(contracts.errors(ENVELOPE, e) == [] for e in envelopes)
    assert len(bench.decoder_events("reception_omitted")) == 2


def test_repeated_end_form_belongs_to_the_alert_that_ended(bench):
    """Seen live: the End form is repeated about twenty times; that is one end, not twenty events."""
    sc = scenario().idle(10).trigger(ALERT, seconds=5).sustain(SUBCH, 6).end(SUBCH, seconds=3, rate=10).idle(40)
    bench.run(sc)
    assert bench.events() == ["warning.observed", "warning.transmission_ended"]
    assert bench.decoder_events("end_without_instance") == []
    alert_id = bench.instances()[0]["alert_id"]
    frames = [dict(r) for r in bench.db.query("SELECT seen_count, decoded FROM raw_frames WHERE alert_key = ?", (alert_id,))]
    end_frames = [f for f in frames if '"form": "end"' in f["decoded"] or '"form":"end"' in f["decoded"]]
    assert end_frames and sum(f["seen_count"] for f in end_frames) >= 20


def test_end_form_without_any_alert_is_logged_once_not_per_frame(bench):
    bench.run(scenario().idle(10).end(SUBCH, seconds=4, rate=10).idle(5))
    assert bench.envelopes() == []
    stray = bench.decoder_events("end_without_instance")
    assert len(stray) == 1


def test_new_alert_right_after_an_end_is_a_new_instance(bench):
    """The End repetitions of the first alert must not swallow the next one."""
    second = Alert(stage=0, iid=4, subchid=SUBCH, codes=[("Z1:87B", None)])
    sc = scenario().idle(10).trigger(ALERT, 5).sustain(SUBCH, 4).end(SUBCH, seconds=2)
    sc.trigger(second, 5).sustain(SUBCH, 4).end(SUBCH, seconds=2).idle(5)
    bench.run(sc)
    assert bench.events() == ["warning.observed", "warning.transmission_ended"] * 2
    assert len({e["alert_id"] for e in bench.envelopes()}) == 2
