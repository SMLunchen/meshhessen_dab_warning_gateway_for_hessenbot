"""SQL used by more than one component. All writers take an open transaction."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .db import Database
from .util import canonical_json, redact

OUTBOX_PENDING = "pending"
OUTBOX_DELIVERED = "delivered"
OUTBOX_DEAD = "dead_letter"
OUTBOX_CONFLICT = "conflict"
OUTBOX_SET_ASIDE = "set_aside"  # a dead letter or conflict the operator has dealt with; kept, never sent

JOB_PENDING = "pending"
JOB_RUNNING = "running"
JOB_DONE = "done"
JOB_FAILED = "failed"
JOB_SKIPPED = "skipped"
JOB_SUPERSEDED = "superseded"


def dumps(obj: Any) -> str:
    return canonical_json(obj)


def loads(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


# --------------------------------------------------------------------------- receiver


def insert_receiver(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    return int(conn.execute(f"INSERT INTO receiver_instances ({cols}) VALUES ({marks})", tuple(row.values())).lastrowid)


def update_receiver(conn: sqlite3.Connection, receiver_id: int, values: dict[str, Any]) -> None:
    if not values:
        return
    sets = ", ".join(f"{k} = ?" for k in values)
    conn.execute(f"UPDATE receiver_instances SET {sets} WHERE id = ?", (*values.values(), receiver_id))


def add_decoder_event(
    conn: sqlite3.Connection, receiver_id: int | None, at: str, kind: str, detail: dict | None = None,
    alert_id: str | None = None,
) -> None:  # fmt: skip
    conn.execute(
        "INSERT INTO decoder_events (receiver_id, at, kind, alert_id, detail) VALUES (?, ?, ?, ?, ?)",
        (receiver_id, at, kind, alert_id, redact(dumps(detail or {}))),
    )


# --------------------------------------------------------------------------- alerts


def upsert_instance(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    cols = list(row)
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "alert_id")
    conn.execute(
        f"INSERT INTO alert_instances ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
        f"ON CONFLICT(alert_id) DO UPDATE SET {updates}",
        tuple(row.values()),
    )


def insert_revision(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    cols = ", ".join(row)
    conn.execute(
        f"INSERT INTO alert_revisions ({cols}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values())
    )


def insert_outbox(
    conn: sqlite3.Connection, event_id: str, alert_id: str, revision: int, event_type: str, payload: str,
    payload_sha256: str, created_at: str, state: str = OUTBOX_PENDING, error: str | None = None,
) -> None:  # fmt: skip
    conn.execute(
        "INSERT INTO outbox (event_id, alert_id, revision, event_type, payload, payload_sha256, state, created_at,"
        " last_error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (event_id, alert_id, revision, event_type, payload, payload_sha256, state, created_at, error),
    )


def upsert_frame(
    conn: sqlite3.Connection, receiver_id: int | None, alert_key: str, kind: str, sha256: str, frame_hex: str,
    decoded: dict, first_at: str, last_at: str, count: int, decoder_name: str, decoder_version: str, origin: str,
) -> None:  # fmt: skip
    conn.execute(
        "INSERT INTO raw_frames (receiver_id, alert_key, kind, sha256, frame_hex, decoded, first_seen_at,"
        " last_seen_at, seen_count, decoder_name, decoder_version, origin) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(receiver_id, alert_key, sha256) DO UPDATE SET last_seen_at = excluded.last_seen_at,"
        " seen_count = raw_frames.seen_count + excluded.seen_count",
        (receiver_id, alert_key, kind, sha256, frame_hex, dumps(decoded), first_at, last_at, count,
         decoder_name, decoder_version, origin),
    )  # fmt: skip


def revision_row(db: Database, alert_id: str, revision: int) -> sqlite3.Row | None:
    return db.query_one("SELECT * FROM alert_revisions WHERE alert_id = ? AND revision = ?", (alert_id, revision))


def current_revision(db: Database, alert_id: str) -> int:
    return int(db.scalar("SELECT current_revision FROM alert_instances WHERE alert_id = ?", (alert_id,)) or 0)


# --------------------------------------------------------------------------- configuration / audit


def load_overrides(db: Database) -> dict[str, Any]:
    return {r["key"]: loads(r["value"]) for r in db.query("SELECT key, value FROM configuration")}


def save_override(conn: sqlite3.Connection, key: str, value: Any, at: str, actor: str) -> None:
    conn.execute(
        "INSERT INTO configuration (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at,"
        " updated_by = excluded.updated_by",
        (key, dumps(value), at, actor),
    )


def audit(conn: sqlite3.Connection, at: str, actor: str, role: str, action: str, detail: dict | None = None,
          remote: str | None = None) -> None:  # fmt: skip
    conn.execute(
        "INSERT INTO audit_events (at, actor, role, action, detail, remote) VALUES (?, ?, ?, ?, ?, ?)",
        # Secrets are removed before anything is written: logs and exports read from here.
        (at, actor, role, action, redact(dumps(detail or {})), remote),
    )


# --------------------------------------------------------------------------- outbox reads


FUNCTION_TEST_LIKE = '%"function_test"%'  # how the flag looks inside the stored JSON list


def backfill_function_test(db: Database, test_codes: list[str]) -> int:
    """Mark instances stored before the function test was known. Returns rows changed.

    The flag is a derived reading aid on the instance; revisions and events are untouched.
    """
    from .relevance import is_function_test_area  # local: keeps the storage layer free of cycles

    if not test_codes:
        return 0
    changed = []
    for row in db.query(
        "SELECT alert_id, flags, runtime FROM alert_instances WHERE scope = 'te' AND flags NOT LIKE ?",
        (FUNCTION_TEST_LIKE,),
    ):
        runtime = loads(row["runtime"], {})
        if runtime.get("area_scope") == "coded" and runtime.get("area_complete") \
                and is_function_test_area(runtime.get("codes") or [], test_codes):
            flags = sorted({*loads(row["flags"], []), "function_test"})
            changed.append((dumps(flags), row["alert_id"]))
    if changed:
        with db.write() as conn:
            conn.executemany("UPDATE alert_instances SET flags = ? WHERE alert_id = ?", changed)
    return len(changed)


def function_test_summary(db: Database, since_iso: str) -> dict:
    row = db.query_one(
        "SELECT MAX(first_seen_at) AS last_at, COUNT(*) AS total,"
        " SUM(CASE WHEN first_seen_at >= ? THEN 1 ELSE 0 END) AS recent"
        " FROM alert_instances WHERE flags LIKE ?",
        (since_iso, FUNCTION_TEST_LIKE),
    )
    return {"last_at": row["last_at"], "total": int(row["total"] or 0), "last_24h": int(row["recent"] or 0)}


def outbox_counts(db: Database) -> dict[str, int]:
    counts = {OUTBOX_PENDING: 0, OUTBOX_DELIVERED: 0, OUTBOX_DEAD: 0, OUTBOX_CONFLICT: 0, OUTBOX_SET_ASIDE: 0}
    for row in db.query("SELECT state, COUNT(*) AS n FROM outbox GROUP BY state"):
        counts[row["state"]] = row["n"]
    return counts
