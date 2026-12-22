"""Ingest logic of the bot mock, independent of any web framework."""

from __future__ import annotations

import hmac
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ..contracts import ENVELOPE, RECEIVER_STATUS, Contracts
from ..util import canonical_json, sha256_hex

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    gateway_id TEXT NOT NULL,
    alert_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    mode TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    payload TEXT NOT NULL,
    received_at TEXT NOT NULL,
    parked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS revisions (
    gateway_id TEXT NOT NULL,
    alert_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (gateway_id, alert_id, revision)
);
CREATE TABLE IF NOT EXISTS conflicts (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    gateway_id TEXT,
    event_id TEXT,
    reason TEXT NOT NULL,
    payload TEXT
);
CREATE TABLE IF NOT EXISTS receiver_status (
    gateway_id TEXT PRIMARY KEY,
    received_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


@dataclass
class Faults:
    """Fault injection for tests."""

    offline: bool = False
    statuses: list[int] = field(default_factory=list)  # answer the next requests with these codes
    retry_after: int | None = None
    lose_acks: int = 0  # store the event, then pretend the response got lost
    bad_acks: int = 0  # store the event, acknowledge with a wrong event_id


class ConnectionLost(Exception):
    """Raised instead of a response: the request may or may not have been processed."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class BotIngest:
    def __init__(self, contracts: Contracts, tokens: dict[str, str], path: str = ":memory:",
                 max_request_bytes: int = 262144) -> None:  # fmt: skip
        self.contracts = contracts
        self.tokens = dict(tokens)  # token -> gateway_id
        self.max_request_bytes = max_request_bytes
        self.faults = Faults()
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(SCHEMA)
        self.requests = 0

    # ------------------------------------------------------------------ helpers

    def _gateway_for(self, token: str | None) -> str | None:
        if not token:
            return None
        for known, gateway_id in self.tokens.items():
            if hmac.compare_digest(known.encode(), token.encode()):
                return gateway_id
        return None

    def _conflict(self, gateway_id: str | None, event_id: str | None, reason: str, payload: str | None) -> None:
        self._db.execute(
            "INSERT INTO conflicts (at, gateway_id, event_id, reason, payload) VALUES (?, ?, ?, ?, ?)",
            (_now(), gateway_id, event_id, reason, payload),
        )

    def _precheck(self, token: str | None, raw: bytes) -> tuple[int, dict] | tuple[None, str]:
        self.requests += 1
        if self.faults.offline:
            raise ConnectionLost("bot offline")
        if self.faults.statuses:
            status = self.faults.statuses.pop(0)
            return status, {"error": "injected", "retry_after": self.faults.retry_after}
        gateway_id = self._gateway_for(token)
        if gateway_id is None:
            return 401, {"error": "unauthorized"}
        if len(raw) > self.max_request_bytes:
            return 413, {"error": "request too large", "limit": self.max_request_bytes}
        return None, gateway_id

    # ------------------------------------------------------------------ API

    def ingest(self, token: str | None, raw: bytes) -> tuple[int, dict[str, Any]]:
        """POST /api/v1/warnings/ingest"""
        with self._lock:
            status, value = self._precheck(token, raw)
            if status is not None:
                return status, value  # type: ignore[return-value]
            gateway_id = str(value)
            try:
                envelope = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return 400, {"error": "body is not UTF-8 JSON"}
            errors = self.contracts.errors(ENVELOPE, envelope)
            if errors:
                return 422, {"error": "schema violation", "details": errors[:10]}
            if envelope["gateway_id"] != gateway_id:
                self._conflict(gateway_id, envelope.get("event_id"), "gateway_id does not belong to token", None)
                return 403, {"error": "gateway_id does not match the token"}

            event_id = envelope["event_id"]
            payload = canonical_json(envelope)
            digest = sha256_hex(payload)
            known = self._db.execute("SELECT payload_sha256 FROM events WHERE event_id = ?", (event_id,)).fetchone()
            if known is not None:
                if known["payload_sha256"] == digest:
                    return self._ack(event_id, 200, duplicate=True)
                self._conflict(gateway_id, event_id, "event_id reused with different payload", payload)
                return 409, {"error": "event_id already stored with different content", "event_id": event_id}

            alert_id, revision = envelope["alert_id"], envelope["revision"]
            parked = 0
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if envelope["event_type"] == "warning.enriched":
                    original = self._db.execute(
                        "SELECT 1 FROM revisions WHERE gateway_id = ? AND alert_id = ? AND revision = ?",
                        (gateway_id, alert_id, revision),
                    ).fetchone()
                    parked = 0 if original else 1  # enrichment before its original: keep, do not use
                else:
                    content = sha256_hex(canonical_json([envelope["source"], envelope["warning"]]))
                    existing = self._db.execute(
                        "SELECT content_sha256 FROM revisions WHERE gateway_id = ? AND alert_id = ? AND revision = ?",
                        (gateway_id, alert_id, revision),
                    ).fetchone()
                    if existing is not None:
                        self._db.execute("ROLLBACK")
                        self._conflict(gateway_id, event_id, "revision already stored under another event_id", payload)
                        return 409, {"error": "revision conflict", "alert_id": alert_id, "revision": revision}
                    self._db.execute(
                        "INSERT INTO revisions (gateway_id, alert_id, revision, event_id, content_sha256)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (gateway_id, alert_id, revision, event_id, content),
                    )
                self._db.execute(
                    "INSERT INTO events (event_id, gateway_id, alert_id, revision, event_type, mode, payload_sha256,"
                    " payload, received_at, parked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event_id, gateway_id, alert_id, revision, envelope["event_type"], envelope["mode"], digest,
                     payload, _now(), parked),
                )  # fmt: skip
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            return self._ack(event_id, 201, duplicate=False)

    def _ack(self, event_id: str, status: int, duplicate: bool) -> tuple[int, dict[str, Any]]:
        # Only reached after the commit: the acknowledgement confirms persistent storage.
        if self.faults.lose_acks > 0:
            self.faults.lose_acks -= 1
            raise ConnectionLost("acknowledgement lost")
        if self.faults.bad_acks > 0:
            self.faults.bad_acks -= 1
            event_id = "00000000-0000-0000-0000-000000000000"
        return status, {"event_id": event_id, "status": "accepted", "stored": True, "duplicate": duplicate}

    def receiver_status(self, token: str | None, raw: bytes) -> tuple[int, dict[str, Any]]:
        """POST /api/v1/warnings/receivers/status"""
        with self._lock:
            status, value = self._precheck(token, raw)
            if status is not None:
                return status, value  # type: ignore[return-value]
            gateway_id = str(value)
            try:
                report = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return 400, {"error": "body is not UTF-8 JSON"}
            errors = self.contracts.errors(RECEIVER_STATUS, report)
            if errors:
                return 422, {"error": "schema violation", "details": errors[:10]}
            if report["gateway_id"] != gateway_id:
                return 403, {"error": "gateway_id does not match the token"}
            self._db.execute(
                "INSERT INTO receiver_status (gateway_id, received_at, payload) VALUES (?, ?, ?)"
                " ON CONFLICT(gateway_id) DO UPDATE SET received_at = excluded.received_at,"
                " payload = excluded.payload",
                (gateway_id, _now(), canonical_json(report)),
            )
            return 200, {"status": "accepted"}

    def health(self, token: str | None) -> tuple[int, dict[str, Any]]:
        """GET /api/v1/warnings/health"""
        if self.faults.offline:
            raise ConnectionLost("bot offline")
        if self._gateway_for(token) is None:
            return 401, {"error": "unauthorized"}
        return 200, {"status": "ok", "api": "v1"}

    # ------------------------------------------------------------------ inspection

    def events(self, alert_id: str | None = None) -> list[dict[str, Any]]:
        sql, params = "SELECT payload FROM events", ()
        if alert_id:
            sql, params = sql + " WHERE alert_id = ?", (alert_id,)
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY rowid", params).fetchall()
        return [json.loads(r["payload"]) for r in rows]

    def event_rows(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT event_id, gateway_id, alert_id, revision, event_type, mode, received_at, parked"
                " FROM events ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def conflicts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT * FROM conflicts ORDER BY id").fetchall()]

    def last_status(self, gateway_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT payload FROM receiver_status WHERE gateway_id = ?", (gateway_id,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()
