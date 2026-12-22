"""Test harness: run a synthetic scenario through a real pipeline and database."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dabgw.clock import DeterministicIds, VirtualClock
from dabgw.config import Settings
from dabgw.contracts import Contracts
from dabgw.db import Database, open_gateway_db
from dabgw.decoder.replay import Fixture, parse_fixture, run_fixture
from dabgw.decoder.scenario import Alert, Scenario
from dabgw.pipeline import Pipeline

START = datetime(2026, 12, 22, 13, 44, 0, tzinfo=timezone.utc)
SID = 0xD001
SUBCH = 5
ALERT = Alert(stage=0, iid=3, subchid=SUBCH, codes=[("Z1:92C", None)])
TEST_ALERT = Alert(stage=7, iid=9, subchid=SUBCH)


def scenario(name: str = "t", **kwargs: Any) -> Scenario:
    return Scenario(name, "test scenario", kwargs.pop("start", START), **kwargs)


def settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, dict[str, Any]] = {
        "gateway": {"data_dir": str(tmp_path), "gateway_id": "mh-dab-test"},
        "decoder": {"backend": "none", "service_label": "ASA TEST"},
    }
    for key, value in overrides.items():
        section, name = key.split("__", 1)
        values.setdefault(section, {})[name] = value
    return Settings(values)


class Bench:
    """One pipeline on a (possibly shared) database with a virtual clock."""

    def __init__(self, tmp_path: Path, contracts: Contracts, db: Database | None = None, seed: str = "bench",
                 clock: VirtualClock | None = None, mode: str = "replay", **overrides: Any) -> None:  # fmt: skip
        self.tmp_path = tmp_path
        self.contracts = contracts
        self.settings = settings(tmp_path, **overrides)
        self.db = db or open_gateway_db(tmp_path / "gateway.sqlite")
        self.clock = clock or VirtualClock(START, "synced")
        self.pipeline = Pipeline(
            self.db, contracts, self.settings, self.clock, DeterministicIds(seed), mode, "test",
            backend_name="fixture", backend_version="1", data_dir=tmp_path,
        )  # fmt: skip

    def run(self, sc: Scenario | Fixture, until: float | None = None, start_at: float = 0.0) -> "Bench":
        fixture = sc if isinstance(sc, Fixture) else parse_fixture(sc.text(), sc.name)
        run_fixture(fixture, self.pipeline, until=until, start_at=start_at)
        return self

    # ------------------------------------------------------------------ inspection

    def envelopes(self, alert_id: str | None = None) -> list[dict]:
        sql = "SELECT payload FROM outbox"
        params: tuple = ()
        if alert_id:
            sql += " WHERE alert_id = ?"
            params = (alert_id,)
        return [json.loads(r["payload"]) for r in self.db.query(sql + " ORDER BY seq", params)]

    def events(self) -> list[str]:
        return [e["event_type"] for e in self.envelopes()]

    def instances(self) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM alert_instances ORDER BY first_seen_at, alert_id")]

    def decoder_events(self, kind_prefix: str = "") -> list[dict]:
        rows = self.db.query("SELECT kind, detail, alert_id FROM decoder_events ORDER BY id")
        return [dict(r) for r in rows if r["kind"].startswith(kind_prefix)]

    def close(self) -> None:
        self.pipeline.close()
