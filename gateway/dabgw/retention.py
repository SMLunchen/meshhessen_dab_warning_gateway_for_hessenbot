"""Retention and storage guard.

Defaults (all configurable): warnings 365 days, decoder events 90 days,
detailed RF series 7 days, roll-ups 90 days, delivery log 90 days, artefacts
by quota.

Rules:

* Nothing that is still open is removed: no active instance, no undelivered
  outbox entry.
* An acknowledgement never deletes anything; only age does.
* When free space runs low, raw recordings are stopped and old artefacts and
  detailed metrics go first. Warnings are the last thing that may fail for
  lack of space, and the condition is reported instead of happening silently.
"""

from __future__ import annotations

import logging
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import store
from .artifacts import ArtifactStore
from .config import Settings
from .db import Database
from .util import rfc3339_ms

log = logging.getLogger(__name__)


class Retention:
    def __init__(self, db: Database, metrics_db: Database | None, settings: Settings,
                 artifacts: ArtifactStore | None, data_dir: Path) -> None:  # fmt: skip
        self.db = db
        self.metrics_db = metrics_db
        self.settings = settings
        self.artifacts = artifacts
        self.data_dir = data_dir
        self.storage_low = False
        self.last_run_at: datetime | None = None
        self.last_result: dict[str, Any] = {}

    def disk(self) -> dict[str, Any]:
        try:
            usage = shutil.disk_usage(self.data_dir)
        except OSError:
            return {"free_mb": None, "total_mb": None, "low": self.storage_low, "min_free_mb": None}
        free_mb = usage.free / 1048576
        minimum = float(self.settings.get("retention.min_free_mb"))
        return {
            "free_mb": round(free_mb, 1),
            "total_mb": round(usage.total / 1048576, 1),
            "low": free_mb < minimum,
            "min_free_mb": minimum,
        }

    def check_storage(self) -> bool:
        """Returns True while space is low. Called often; cheap."""
        low = bool(self.disk()["low"])
        if low and not self.storage_low:
            log.error("free space below retention.min_free_mb: raw recordings are suspended")
            with self.db.write() as conn:
                store.add_decoder_event(
                    conn, None, rfc3339_ms(datetime.now(timezone.utc)), "storage_low", self.disk()
                )
        elif not low and self.storage_low:
            with self.db.write() as conn:
                store.add_decoder_event(conn, None, rfc3339_ms(datetime.now(timezone.utc)), "storage_ok", self.disk())
        self.storage_low = low
        return low

    def run_once(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        cfg = self.settings.section("retention")
        result: dict[str, Any] = {}

        def before(days: float) -> str:
            return rfc3339_ms(now - timedelta(days=float(days)))

        # --- warnings: complete instances only, never anything still open or undelivered
        cutoff = before(cfg["alerts_days"])
        old = [
            r["alert_id"]
            for r in self.db.query(
                "SELECT alert_id FROM alert_instances WHERE last_seen_at < ? AND state NOT IN ('active', 'pre_trigger')"
                " AND alert_id NOT IN (SELECT alert_id FROM outbox WHERE state = 'pending')",
                (cutoff,),
            )
        ]
        # The ASA function test is no warning: its instances go after a few days, delivered or
        # not. Otherwise a gateway without a bot would queue some 580 test events per day.
        function_tests = [
            r["alert_id"]
            for r in self.db.query(
                "SELECT alert_id FROM alert_instances WHERE flags LIKE ? AND last_seen_at < ?"
                " AND state NOT IN ('active', 'pre_trigger')",
                (store.FUNCTION_TEST_LIKE, before(cfg["function_test_days"])),
            )
        ]
        result["function_tests_removed"] = len(set(function_tests) - set(old))
        old = list(dict.fromkeys([*old, *function_tests]))
        for alert_id in old:
            if self.artifacts is not None:
                for ref in self.db.query(
                    "SELECT id, rel_path FROM raw_artifact_refs WHERE alert_id = ? AND deleted_at IS NULL", (alert_id,)
                ):
                    self.artifacts.delete(ref["id"], ref["rel_path"], "retention")
            with self.db.write() as conn:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('retention_delete', '1')")
                try:
                    events = [r[0] for r in conn.execute("SELECT event_id FROM outbox WHERE alert_id = ?", (alert_id,))]
                    for event_id in events:
                        conn.execute("DELETE FROM delivery_attempts WHERE event_id = ?", (event_id,))
                    conn.execute("DELETE FROM outbox WHERE alert_id = ?", (alert_id,))
                    conn.execute(
                        "DELETE FROM processor_results WHERE job_id IN"
                        " (SELECT job_id FROM processor_jobs WHERE alert_id = ?)",
                        (alert_id,),
                    )
                    conn.execute("DELETE FROM processor_jobs WHERE alert_id = ?", (alert_id,))
                    conn.execute("DELETE FROM raw_frames WHERE alert_key = ?", (alert_id,))
                    conn.execute("DELETE FROM raw_artifact_refs WHERE alert_id = ?", (alert_id,))
                    conn.execute("DELETE FROM decoder_events WHERE alert_id = ?", (alert_id,))
                    conn.execute("DELETE FROM alert_revisions WHERE alert_id = ?", (alert_id,))
                    conn.execute("DELETE FROM alert_instances WHERE alert_id = ?", (alert_id,))
                finally:
                    conn.execute("UPDATE meta SET value = '0' WHERE key = 'retention_delete'")
        result["alerts_removed"] = len(old) - result["function_tests_removed"]

        with self.db.write() as conn:
            result["decoder_events_removed"] = conn.execute(
                "DELETE FROM decoder_events WHERE at < ? AND alert_id IS NULL", (before(cfg["decoder_events_days"]),)
            ).rowcount
            result["unassigned_frames_removed"] = conn.execute(
                "DELETE FROM raw_frames WHERE alert_key = '' AND last_seen_at < ?",
                (before(cfg["decoder_events_days"]),),
            ).rowcount
            result["delivery_attempts_removed"] = conn.execute(
                "DELETE FROM delivery_attempts WHERE at < ? AND event_id NOT IN"
                " (SELECT event_id FROM outbox WHERE state = 'pending')",
                (before(cfg["delivery_log_days"]),),
            ).rowcount
            conn.execute("DELETE FROM audit_events WHERE at < ?", (before(max(cfg["alerts_days"], 365)),))

        if self.metrics_db is not None:
            ts = time.time() if now is None else now.timestamp()
            detail_days = float(cfg["rf_detail_days"])
            if self.check_storage():
                detail_days = min(detail_days, 1.0)  # space is short: detail goes first
            with self.metrics_db.write() as conn:
                result["rf_samples_removed"] = conn.execute(
                    "DELETE FROM rf_samples WHERE ts < ?", (int(ts - detail_days * 86400),)
                ).rowcount
                conn.execute("DELETE FROM sys_samples WHERE ts < ?", (int(ts - detail_days * 86400),))
                conn.execute(
                    "DELETE FROM rf_rollup WHERE ts < ?", (int(ts - float(cfg["rf_rollup_days"]) * 86400),)
                )

        if self.artifacts is not None:
            self.artifacts.quota_bytes = int(float(self.settings.get("recording.artifact_quota_mb")) * 1048576)
            if self.storage_low:
                self.artifacts.quota_bytes = min(self.artifacts.quota_bytes, self.artifacts.used_bytes() // 2)
            result["artifacts_removed"] = self.artifacts.enforce_quota()

        self.db.checkpoint()
        self.last_run_at, self.last_result = now, result
        return result
