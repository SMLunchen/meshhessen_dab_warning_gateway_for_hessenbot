"""The nationwide ASA function test on "DR Deutschland" (5C).

Seen live from the first hour of reception: every five minutes a 30 s alert for the
published test location 1253-3513-3668 (Eiffel Tower, Paris), announcement only. It is
real signalling, so it is archived and handed over like any other alert - but it is
marked, kept out of the way in the interface, and must not use up the space or the
queue that real warnings need.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from dabgw import store
from dabgw.decoder.scenario import Alert
from dabgw.fic import location
from dabgw.relevance import is_function_test_area
from dabgw.retention import Retention

from helpers import ALERT, SUBCH, Bench, scenario

TEST_SPOT = ["Z1:894095"]
# As broadcast: one location code with four sub-areas around the test spot.
PARIS = ["Z1:894090", "Z1:894091", "Z1:894094", "Z1:894095"]
FUNCTION_TEST = Alert(stage=0, iid=15, subchid=SUBCH, codes=[(code, None) for code in PARIS])


@pytest.fixture
def bench(tmp_path, contracts):
    b = Bench(tmp_path, contracts)
    yield b
    b.close()


def one_test_alert(sc, alert=FUNCTION_TEST):
    return sc.idle(8).trigger(alert, seconds=5).sustain(SUBCH, 4).end(SUBCH, seconds=2).idle(4)


def test_published_entry_code_is_the_configured_test_spot():
    zone, digits = location.parse_presentation_code("1253-3513-3668")
    assert location.format_code(zone, digits) == TEST_SPOT[0]


def test_only_alerts_for_the_test_spot_itself_count_as_function_test():
    assert is_function_test_area(PARIS, TEST_SPOT)
    assert is_function_test_area(["Z1:894095"], TEST_SPOT)
    assert not is_function_test_area(["Z1:8940"], TEST_SPOT)  # a wider area that merely contains the spot
    assert not is_function_test_area([*PARIS, "Z1:87BDAB"], TEST_SPOT)  # the spot plus Frankfurt
    assert not is_function_test_area(["Z1:87BDAB"], TEST_SPOT)
    assert not is_function_test_area(["Z2:894095"], TEST_SPOT)
    assert not is_function_test_area([], TEST_SPOT) and not is_function_test_area(PARIS, [])
    assert not is_function_test_area(PARIS, ["Z1:8"]) and not is_function_test_area(PARIS, ["nonsense"])


def test_function_test_is_marked_but_signalled_facts_and_hand_over_stay(bench):
    bench.run(one_test_alert(scenario()))
    instance = bench.instances()[0]
    assert "function_test" in instance["flags"] and instance["relevance"] == "outside"
    envelopes = bench.envelopes()
    assert [e["event_type"] for e in envelopes] == ["warning.observed", "warning.transmission_ended"]
    for envelope in envelopes:
        assert any(n.startswith("asa_function_test") for n in envelope["evidence"]["notes"])
        # Nothing about the signalling is rewritten: it was sent as a real alert.
        assert envelope["warning"]["test_status"] == "actual" and envelope["source"]["stage_raw"] == 0
        assert envelope["warning"]["area"]["location_codes"] == PARIS
    assert [r["state"] for r in bench.db.query("SELECT state FROM outbox")] == ["pending", "pending"]


def test_a_running_function_test_is_told_apart_from_a_running_alert(tmp_path, contracts):
    """The overview says "function test running" instead of "alert active" every five minutes."""
    for alert, expected in ((FUNCTION_TEST, True), (ALERT, False)):
        bench = Bench(tmp_path / str(expected), contracts)
        bench.run(one_test_alert(scenario(), alert=alert), until=14.0)  # in the Sustain phase
        assert [a["function_test"] for a in bench.pipeline.status()["open_alerts"]] == [expected]
        bench.close()


def test_an_ordinary_alert_is_not_marked(bench):
    bench.run(one_test_alert(scenario(), alert=ALERT))
    assert "function_test" not in bench.instances()[0]["flags"]
    assert not any(n.startswith("asa_function_test") for e in bench.envelopes() for n in e["evidence"]["notes"])


def test_marking_can_be_switched_off(tmp_path, contracts):
    bench = Bench(tmp_path, contracts, asa__function_test_codes=[])
    bench.run(one_test_alert(scenario()))
    assert "function_test" not in bench.instances()[0]["flags"]
    # ... and instances stored before the test was known are marked afterwards.
    assert store.backfill_function_test(bench.db, TEST_SPOT) == 1
    assert "function_test" in bench.instances()[0]["flags"]
    assert store.backfill_function_test(bench.db, TEST_SPOT) == 0
    bench.close()


def test_only_the_latest_function_test_recordings_are_kept(bench):
    sc = scenario()
    for _ in range(5):
        one_test_alert(sc)
    one_test_alert(sc, alert=ALERT)  # a real alert in between keeps its recording
    for _ in range(2):
        one_test_alert(sc)
    bench.run(sc)
    instances = bench.instances()
    assert len(instances) == 8
    kept = {r["alert_id"] for r in bench.db.query("SELECT alert_id FROM raw_artifact_refs WHERE deleted_at IS NULL")}
    tests = [i["alert_id"] for i in instances if "function_test" in i["flags"]]
    real = [i["alert_id"] for i in instances if "function_test" not in i["flags"]]
    assert len(tests) == 7 and len(real) == 1
    assert real[0] in kept
    assert kept & set(tests) == set(tests[-3:])  # the three latest, in time order
    removed = [r["note"] for r in bench.db.query("SELECT note FROM raw_artifact_refs WHERE deleted_at IS NOT NULL")]
    assert removed and all(note == "deleted:function_test_superseded" for note in removed)


def test_function_test_instances_expire_even_when_never_delivered(bench):
    """Without a bot nothing is delivered. Real warnings wait; some 580 test events per day do not."""
    sc = one_test_alert(scenario())
    one_test_alert(sc, alert=ALERT)
    bench.run(sc)
    retention = Retention(bench.db, None, bench.settings, bench.pipeline.artifacts, bench.tmp_path)
    assert retention.run_once(bench.clock.now() + timedelta(days=3))["function_tests_removed"] == 0
    result = retention.run_once(bench.clock.now() + timedelta(days=8))
    assert result["function_tests_removed"] == 1 and result["alerts_removed"] == 0
    left = bench.instances()
    assert len(left) == 1 and "function_test" not in left[0]["flags"]
    assert bench.db.scalar("SELECT COUNT(*) FROM outbox WHERE state = 'pending'") == 2  # the real one still waits
    summary = store.function_test_summary(bench.db, "2000-01-01T00:00:00.000Z")
    assert summary == {"last_at": None, "total": 0, "last_24h": 0}
