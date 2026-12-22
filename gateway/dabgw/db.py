"""SQLite access.

Two database files are used on purpose:

``gateway.sqlite``  warnings, revisions, outbox, audit - ``synchronous=FULL``;
                    nothing in here may be lost by a power cut after commit.
``metrics.sqlite``  RF and system time series - ``synchronous=NORMAL``; a lot
                    of small writes that must never be able to wear out or fill
                    the file holding the warnings.

All writes go through :meth:`Database.write`, which serialises them in one
``BEGIN IMMEDIATE`` transaction. Readers use their own per-thread connection
(WAL), so the web interface cannot block reception.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator

GATEWAY_SCHEMA_VERSION = 1
METRICS_SCHEMA_VERSION = 1

GATEWAY_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receiver_instances (
    id INTEGER PRIMARY KEY,
    boot_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    stopped_at TEXT,
    mode TEXT NOT NULL,
    gateway_id TEXT NOT NULL,
    software_version TEXT NOT NULL,
    origin TEXT NOT NULL,
    decoder_name TEXT,
    decoder_version TEXT,
    channel TEXT,
    frequency_hz INTEGER,
    ensemble_id TEXT,
    ensemble_label TEXT,
    ecc TEXT,
    hardware TEXT
);

CREATE TABLE IF NOT EXISTS decoder_events (
    id INTEGER PRIMARY KEY,
    receiver_id INTEGER REFERENCES receiver_instances(id),
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    alert_id TEXT,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS decoder_events_at ON decoder_events(at);
CREATE INDEX IF NOT EXISTS decoder_events_alert ON decoder_events(alert_id);

CREATE TABLE IF NOT EXISTS alert_instances (
    alert_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    gateway_id TEXT NOT NULL,
    receiver_id INTEGER REFERENCES receiver_instances(id),
    scope TEXT NOT NULL,              -- te: tuned ensemble, oe: reference to another ensemble
    ensemble_id TEXT,
    ecc TEXT,
    other_ensemble_id TEXT,
    subchannel_id INTEGER,
    service_id TEXT,
    incident_id INTEGER,
    stage_raw INTEGER,
    state TEXT NOT NULL,              -- pre_trigger, active, ended, lapsed, discarded
    phase TEXT NOT NULL,              -- pre_trigger, trigger, sustain, end, unknown
    published INTEGER NOT NULL DEFAULT 0,
    test_status TEXT NOT NULL,
    current_revision INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    trigger_at TEXT,
    ended_at TEXT,
    end_reason TEXT,
    text_origin TEXT NOT NULL DEFAULT 'none',
    content_status TEXT NOT NULL DEFAULT 'absent',
    area_status TEXT NOT NULL DEFAULT 'unknown',
    relevance TEXT NOT NULL DEFAULT 'unknown',
    flags TEXT NOT NULL DEFAULT '[]',
    runtime TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS alert_instances_seen ON alert_instances(first_seen_at);
CREATE INDEX IF NOT EXISTS alert_instances_state ON alert_instances(state);

CREATE TABLE IF NOT EXISTS alert_revisions (
    alert_id TEXT NOT NULL REFERENCES alert_instances(alert_id),
    revision INTEGER NOT NULL,
    event_id TEXT NOT NULL UNIQUE,
    event_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    envelope TEXT NOT NULL,
    envelope_sha256 TEXT NOT NULL,
    original_text TEXT,
    original_text_sha256 TEXT,
    text_origin TEXT NOT NULL,
    content_status TEXT NOT NULL,
    phase TEXT NOT NULL,
    raw TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (alert_id, revision)
);

CREATE TRIGGER IF NOT EXISTS alert_revisions_immutable
BEFORE UPDATE ON alert_revisions
BEGIN
    SELECT RAISE(ABORT, 'alert_revisions are immutable');
END;

CREATE TRIGGER IF NOT EXISTS alert_revisions_retention_only
BEFORE DELETE ON alert_revisions
WHEN COALESCE((SELECT value FROM meta WHERE key = 'retention_delete'), '0') <> '1'
BEGIN
    SELECT RAISE(ABORT, 'alert_revisions may only be removed by retention');
END;

CREATE TABLE IF NOT EXISTS raw_frames (
    id INTEGER PRIMARY KEY,
    receiver_id INTEGER REFERENCES receiver_instances(id),
    alert_key TEXT NOT NULL DEFAULT '',   -- alert_id or '' while unassigned
    kind TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    frame_hex TEXT NOT NULL,
    decoded TEXT NOT NULL DEFAULT '{}',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    decoder_name TEXT NOT NULL,
    decoder_version TEXT NOT NULL,
    origin TEXT NOT NULL,
    UNIQUE (receiver_id, alert_key, sha256)
);
CREATE INDEX IF NOT EXISTS raw_frames_alert ON raw_frames(alert_key);

CREATE TABLE IF NOT EXISTS raw_artifact_refs (
    id INTEGER PRIMARY KEY,
    alert_id TEXT,
    kind TEXT NOT NULL,                   -- fic, audio
    rel_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    decoder_name TEXT NOT NULL,
    decoder_version TEXT NOT NULL,
    origin TEXT NOT NULL,
    note TEXT,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS raw_artifact_alert ON raw_artifact_refs(alert_id);

CREATE TABLE IF NOT EXISTS processor_jobs (
    job_id TEXT PRIMARY KEY,
    alert_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    input_sha256 TEXT NOT NULL,
    aux_mode TEXT NOT NULL,
    state TEXT NOT NULL,                  -- pending, running, done, failed, skipped, superseded
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    constraints TEXT NOT NULL DEFAULT '{}',
    last_error TEXT,
    UNIQUE (alert_id, revision)
);
CREATE INDEX IF NOT EXISTS processor_jobs_state ON processor_jobs(state);

CREATE TABLE IF NOT EXISTS processor_results (
    id INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES processor_jobs(job_id),
    received_at TEXT NOT NULL,
    http_status INTEGER,
    response TEXT,
    status TEXT,
    valid INTEGER NOT NULL DEFAULT 0,
    errors TEXT NOT NULL DEFAULT '[]',
    disposition TEXT NOT NULL,            -- forwarded, shadow, rejected, archived_stale, local_only, transport_error
    summary TEXT,
    summary_utf8_bytes INTEGER,
    runtime_ms INTEGER,
    enriched_event_id TEXT
);
CREATE INDEX IF NOT EXISTS processor_results_job ON processor_results(job_id);

CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    alert_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    state TEXT NOT NULL,                  -- pending, delivered, dead_letter, conflict, set_aside
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    last_http_status INTEGER,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS outbox_state ON outbox(state, seq);
CREATE INDEX IF NOT EXISTS outbox_alert ON outbox(alert_id, seq);

CREATE TABLE IF NOT EXISTS delivery_attempts (
    id INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL,
    at TEXT NOT NULL,
    duration_ms INTEGER,
    http_status INTEGER,
    outcome TEXT NOT NULL,
    error TEXT,
    response TEXT
);
CREATE INDEX IF NOT EXISTS delivery_attempts_event ON delivery_attempts(event_id);

CREATE TABLE IF NOT EXISTS configuration (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    role TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    remote TEXT
);
"""

METRICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rf_samples (
    ts INTEGER PRIMARY KEY,               -- unix seconds, UTC
    snr_db REAL,
    signal_dbfs REAL,
    freq_offset_hz REAL,
    gain_db REAL,
    fib_ok INTEGER,
    fib_crc_failed INTEGER,
    rf_locked INTEGER,
    ews_seen INTEGER
);

CREATE TABLE IF NOT EXISTS rf_rollup (
    ts INTEGER PRIMARY KEY,               -- start of the minute
    samples INTEGER NOT NULL,
    snr_min REAL, snr_max REAL, snr_avg REAL, snr_median REAL,
    freq_offset_avg REAL,
    fib_ok INTEGER, fib_crc_failed INTEGER,
    locked_samples INTEGER
);

CREATE TABLE IF NOT EXISTS sys_samples (
    ts INTEGER PRIMARY KEY,
    cpu_pct REAL,
    load1 REAL,
    mem_used_mb REAL,
    mem_total_mb REAL,
    rss_mb REAL,
    threads INTEGER,
    temp_c REAL,
    disk_free_mb REAL,
    disk_total_mb REAL,
    db_mb REAL,
    artifacts_mb REAL
);
"""


class Database:
    def __init__(self, path: str | Path, schema: str, version: int, synchronous: str = "FULL") -> None:
        self.path = str(path)
        self._synchronous = synchronous
        self._lock = threading.RLock()
        self._local = threading.local()
        self._readers: list[sqlite3.Connection] = []
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._writer = self._connect()
        with self._lock:
            self._writer.executescript(schema)
            row = self._writer.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None:
                self._writer.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(version),))
            elif int(row[0]) > version:
                raise RuntimeError(
                    f"{self.path}: schema version {row[0]} is newer than this software ({version})"
                )
            self._writer.commit()

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA synchronous={self._synchronous}")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        return conn

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One atomic transaction. Everything inside commits together or not at all."""
        with self._lock:
            self._writer.execute("BEGIN IMMEDIATE")
            try:
                yield self._writer
            except BaseException:
                self._writer.execute("ROLLBACK")
                raise
            else:
                self._writer.execute("COMMIT")

    def _reader(self) -> sqlite3.Connection:
        if self.path == ":memory:":
            return self._writer
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect(readonly=True)
            self._local.conn = conn
            with self._lock:
                self._readers.append(conn)
        return conn

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        if self.path == ":memory:":
            with self._lock:
                return self._writer.execute(sql, params).fetchall()
        return self._reader().execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: tuple | dict = ()) -> Any:
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    def integrity_check(self) -> str:
        with self._lock:
            return str(self._writer.execute("PRAGMA integrity_check").fetchone()[0])

    def checkpoint(self) -> None:
        with self._lock:
            self._writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def backup_to(self, dest: str | Path) -> None:
        """Consistent online copy (used by the documented backup procedure and exports)."""
        target = sqlite3.connect(str(dest))
        try:
            with self._lock:
                self._writer.backup(target)
        finally:
            target.close()

    def size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(self.path + suffix)
            if p.exists():
                total += p.stat().st_size
        return total

    def close(self) -> None:
        with self._lock:
            for conn in self._readers:
                with contextlib.suppress(sqlite3.Error):
                    conn.close()
            self._readers.clear()
            with contextlib.suppress(sqlite3.Error):
                self._writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._writer.close()


def open_gateway_db(path: str | Path) -> Database:
    return Database(path, GATEWAY_SCHEMA, GATEWAY_SCHEMA_VERSION, synchronous="FULL")


def open_metrics_db(path: str | Path) -> Database:
    return Database(path, METRICS_SCHEMA, METRICS_SCHEMA_VERSION, synchronous="NORMAL")
