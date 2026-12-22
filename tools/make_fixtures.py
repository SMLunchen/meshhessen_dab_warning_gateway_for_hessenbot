#!/usr/bin/env python3
"""Regenerate the shared synthetic fixtures under contracts/fixtures.

    python tools/make_fixtures.py

Writes replay timelines (contracts/fixtures/replay/*.jsonl) and, by running
them through the real pipeline, the envelopes they must produce
(contracts/fixtures/envelopes/*.json). Both projects - gateway and Hessenbot -
test against these files. Everything here is synthetic test data.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gateway"))

from dabgw.clock import DeterministicIds, VirtualClock  # noqa: E402
from dabgw.config import Settings  # noqa: E402
from dabgw.contracts import ENVELOPE, Contracts  # noqa: E402
from dabgw.db import open_gateway_db  # noqa: E402
from dabgw.decoder.replay import parse_fixture, run_fixture  # noqa: E402
from dabgw.decoder.scenario import Alert, Scenario  # noqa: E402
from dabgw.pipeline import Pipeline  # noqa: E402

START = datetime(2026, 12, 22, 13, 44, 0, tzinfo=timezone.utc)
SID, SUBCH = 0xD001, 5
TEXT = "Übung: In Musterstadt kommt es zu Rauchentwicklung. Meiden Sie den Bereich."
LONG_TEXT = [
    "Übung: Großbrand in einem Lagergebäude in Musterstadt, Stadtteil Nord.",
    "Halten Sie Fenster und Türen geschlossen. Schalten Sie Lüftungen ab.",
    "Verlassen Sie das Gebiet nicht, außer Sie werden dazu aufgefordert.",
]
# Annex C of ETSI TS 104 089: the Cardiff example area.
CARDIFF = [("Z10:B624", 0xCC00), ("Z10:B625", 0xF730), ("Z10:B6283", None), ("Z10:B629", 0x0007)]


def scenario(name: str, description: str) -> Scenario:
    return Scenario(name, description, START, ensemble_label="TEST ENSEMBLE", services={SID: ("ASA TEST", SUBCH)})


def build() -> list[Scenario]:
    out = []

    s = scenario("01-test-stage-with-text", "Test stage (7) alert for the whole ensemble with a single dynamic label.")
    alert = Alert(stage=7, iid=3, subchid=SUBCH)
    s.rf().idle(12).pre_trigger(alert, 3).trigger(alert, 5)
    s.dls(TEXT, at=s.t - 3.0)
    s.sustain(SUBCH, 12).end(SUBCH).idle(5)
    out.append(s)

    s = scenario("02-signal-without-text", "Level 1 Start with location codes, no text service at all.")
    alert = Alert(stage=0, iid=5, subchid=SUBCH, codes=[("Z1:92C", None), ("Z1:92D", None)])
    s.rf().idle(12).trigger(alert, 5).sustain(SUBCH, 10).end(SUBCH).idle(5)
    out.append(s)

    s = scenario("03-text-arrives-later-multi-label", "Text arrives after the first event, as a carousel of three labels.")
    alert = Alert(stage=0, iid=6, subchid=SUBCH, codes=CARDIFF)
    s.rf().idle(12).trigger(alert, 5).sustain(SUBCH, 30)
    for i, label in enumerate(LONG_TEXT * 2):
        s.dls(label, at=s.t - 22.0 + i * 3.0)
    s.end(SUBCH).idle(5)
    out.append(s)

    s = scenario("04-end-missed-reception-gap", "Reception is lost during the Sustain phase; a heartbeat follows the gap.")
    alert = Alert(stage=0, iid=7, subchid=SUBCH)
    s.rf().idle(12).trigger(alert, 5).sustain(SUBCH, 6).gap(90).idle(8)
    out.append(s)

    s = scenario("05-other-ensemble-reference", "Only a reference to an alert carried in another ensemble (OE = 1).")
    alert = Alert(stage=4, iid=2, other_eid=0x1234, codes=[("Z1:92", None)])
    s.rf().idle(12).trigger(alert, 6).idle(25)
    out.append(s)

    s = scenario("06-update-stage-after-start", "A Start stage message, later an Update stage message of the same IId.")
    first = Alert(stage=0, iid=8, subchid=SUBCH, codes=[("Z1:92C", None)])
    update = Alert(stage=1, iid=8, subchid=SUBCH, codes=[("Z1:92C", None), ("Z1:92D", None)])
    s.rf().idle(12).trigger(first, 5)
    s.dls("Übung: Unwetter in Musterstadt. Bleiben Sie in Gebäuden.", at=s.t - 3.0)
    s.sustain(SUBCH, 8).end(SUBCH).idle(20).trigger(update, 5)
    s.dls("Übung: Das Unwetter zieht nach Osten. Bleiben Sie weiter in Gebäuden.", at=s.t - 3.0)
    s.sustain(SUBCH, 8).end(SUBCH).idle(5)
    out.append(s)

    s = scenario("07-heartbeat-only", "No alert at all: heartbeat once per second. Must not produce any event.")
    s.rf().idle(40)
    out.append(s)
    return out


def envelopes(sc: Scenario, contracts: Contracts) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings({"gateway": {"data_dir": tmp, "gateway_id": "mh-dab-01"},
                             "decoder": {"backend": "none", "service_label": "ASA TEST"}})
        db = open_gateway_db(Path(tmp) / "g.sqlite")
        fixture = parse_fixture(sc.text(), sc.name)
        pipeline = Pipeline(db, contracts, settings, VirtualClock(fixture.start_time, "synced"),
                            DeterministicIds(fixture.seed), "replay", f"replay:{sc.name}",
                            backend_name="fixture", backend_version=fixture.sha256[:12], channel="5C")
        run_fixture(fixture, pipeline)
        pipeline.close()
        result = [json.loads(r["payload"]) for r in db.query("SELECT payload FROM outbox ORDER BY seq")]
        db.close()
    for envelope in result:
        errors = contracts.errors(ENVELOPE, envelope)
        if errors:
            raise SystemExit(f"{sc.name}: produced an invalid envelope: {errors[:3]}")
    return result


def main() -> None:
    contracts = Contracts(ROOT / "contracts")
    replay_dir = ROOT / "contracts" / "fixtures" / "replay"
    envelope_dir = ROOT / "contracts" / "fixtures" / "envelopes"
    envelope_dir.mkdir(parents=True, exist_ok=True)
    for sc in build():
        path = sc.write(replay_dir)
        produced = envelopes(sc, contracts)
        (envelope_dir / f"{sc.name}.json").write_text(
            json.dumps(produced, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        print(f"{path.name}: {len(sc.events)} events -> {[e['event_type'] for e in produced]}")


if __name__ == "__main__":
    main()
