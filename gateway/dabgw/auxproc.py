"""AUX interface: optional, exchangeable message processing (contract section 6).

The processor works on a copy. The original revision is in the outbox before a
job is even picked up, so a missing, slow or broken processor never delays or
changes what the bot receives.

``aux.mode``
    disabled        no jobs
    enabled_shadow  jobs run, results are validated and stored locally, nothing
                    is handed to the bot
    enabled         valid results are forwarded as ``warning.enriched``

The gateway checks technical correspondence only (job, revision, hash, enums,
span bounds, byte budget). A syntactically valid result is not automatically
safe; every result is a candidate and the bot's release policy decides.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from . import store
from .config import Settings
from .contracts import ENVELOPE, PROCESSOR_REQUEST, PROCESSOR_RESPONSE, PROCESSOR_SCHEMA_VERSION, Contracts
from .db import Database
from .envelope import build_enriched, serialise
from .lifecycle import AlertState
from .util import redact, rfc3339_ms, sha256_hex, utf8_len

log = logging.getLogger(__name__)

MODE_DISABLED = "disabled"
MODE_SHADOW = "enabled_shadow"
MODE_ENABLED = "enabled"

MAX_RESPONSE_BYTES = 256 * 1024


def build_constraints(aux: dict[str, Any]) -> dict[str, Any]:
    max_parts = max(1, int(aux.get("max_parts", 1)))
    return {
        "max_utf8_bytes": int(aux["max_utf8_bytes"]),
        "reserved_utf8_bytes": int(aux["reserved_utf8_bytes"]),
        # Every radio message has that budget; a result may consist of several of them.
        "max_parts": max_parts,
        "target_parts": min(max_parts, max(1, int(aux.get("target_parts", 1)))),
        "language": aux["language"],
        "preserve_negations": True,
        "preserve_conditions": True,
        "preserve_exceptions": True,
        "preserve_scope": True,
        "allow_new_facts": False,
    }


def build_request(job_id: str, envelope: dict[str, Any], constraints: dict[str, Any]) -> dict[str, Any]:
    alert = {k: v for k, v in envelope.items() if k != "processor"}
    return {
        "schema_version": PROCESSOR_SCHEMA_VERSION,
        "job_id": job_id,
        "alert": alert,
        "input_sha256": sha256_hex(envelope["warning"]["original_text"]),
        "constraints": constraints,
    }


def validate_response(
    contracts: Contracts, response: Any, job_id: str, revision: int, original_text: str, constraints: dict[str, Any]
) -> list[str]:
    """Technical checks of a processor result. An empty list means: admissible."""
    if not isinstance(response, dict):
        return ["response is not a JSON object"]
    errors = contracts.errors(PROCESSOR_RESPONSE, response)
    if errors:
        return [f"schema: {e}" for e in errors[:10]]
    if response["job_id"] != job_id:
        errors.append("job_id does not match the request")
    if response["input_revision"] != revision:
        errors.append("input_revision does not match the requested revision")
    if response["input_sha256"] != sha256_hex(original_text):
        errors.append("input_sha256 does not match the original text")
    summary = response["summary"]
    measured = utf8_len(summary) if summary is not None else 0
    if response["summary_utf8_bytes"] != measured:
        errors.append(f"summary_utf8_bytes is {response['summary_utf8_bytes']}, measured {measured}")
    length = len(original_text)  # code points
    for span in response["evidence_spans"]:
        if not (0 <= span["start"] < span["end"] <= length):
            errors.append(f"evidence span [{span['start']},{span['end']}) outside the original text")
            break
    budget = int(constraints["max_utf8_bytes"]) - int(constraints["reserved_utf8_bytes"])
    # A result of several radio messages: every one of them is checked, because every one of
    # them may go on air. The first is the summary, so that a receiver that only knows the
    # summary sees the beginning and the flags, never something else.
    parts = response.get("parts") or []
    if parts:
        allowed = max(1, int(constraints.get("max_parts", 1)))
        if parts[0] != summary:
            errors.append("parts[0] is not the summary")
        if len(parts) > allowed:
            errors.append(f"{len(parts)} parts, {allowed} allowed")
        for number, part in enumerate(parts, 1):
            if utf8_len(part) > budget:
                errors.append(f"part {number} uses {utf8_len(part)} bytes, budget is {budget} (maximum minus reserve)")
                break
            if part != part.strip():
                errors.append(f"part {number} has leading or trailing whitespace")
                break
        needed = response.get("parts_needed")
        if response["status"] == "candidate" and isinstance(needed, int) and needed > len(parts):
            errors.append(f"candidate needs {needed} parts and delivers {len(parts)}")
    if response["status"] == "candidate":
        if measured > budget:
            errors.append(f"candidate uses {measured} bytes, budget is {budget} (maximum minus reserve)")
        if response["incomplete"] or response["critical_omissions"]:
            errors.append("a candidate must not be incomplete or have critical omissions")
        if summary is not None and summary != summary.strip():
            errors.append("candidate has leading or trailing whitespace")
    return errors


class AuxWorker:
    def __init__(
        self,
        db: Database,
        contracts: Contracts,
        settings: Settings,
        new_id: Callable[[str], str],
        on_enriched: Callable[[], None] = lambda: None,
        wall: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        time_quality: Callable[[], str] = lambda: "uncertain",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.db = db
        self.contracts = contracts
        self.settings = settings
        self._new_id = new_id
        self._on_enriched = on_enriched
        self._wall = wall
        self._time_quality = time_quality
        self._client = client
        self._owns_client = client is None
        self._next_try: dict[str, float] = {}
        self._wake = asyncio.Event()
        self._running = False
        self.last_error: str | None = None
        self.last_result_at: datetime | None = None
        with db.write() as conn:  # jobs interrupted by a restart start over
            conn.execute("UPDATE processor_jobs SET state = ? WHERE state = ?", (store.JOB_PENDING, store.JOB_RUNNING))

    # ------------------------------------------------------------------ planning (inside the revision commit)

    def plan(self, conn: sqlite3.Connection, envelope: dict[str, Any], state: AlertState) -> None:
        """Called inside the transaction that stores a revision."""
        aux = self.settings.section("aux")
        mode = aux["mode"]
        if mode == MODE_DISABLED:
            return
        alert_id, revision = envelope["alert_id"], envelope["revision"]
        now = rfc3339_ms(self._wall())
        # A newer revision supersedes whatever is still waiting for an older one.
        conn.execute(
            "UPDATE processor_jobs SET state = ?, updated_at = ?, last_error = 'superseded by a newer revision'"
            " WHERE alert_id = ? AND revision < ? AND state IN (?, ?)",
            (store.JOB_SUPERSEDED, now, alert_id, revision, store.JOB_PENDING, store.JOB_RUNNING),
        )
        warning = envelope["warning"]
        text = warning["original_text"]
        skip = None
        if not text:
            skip = "signal_only: no original text"
        elif aux["require_complete_text"] and warning["content_status"] != "complete":
            skip = f"text not proven complete (content_status={warning['content_status']})"
        conn.execute(
            "INSERT OR IGNORE INTO processor_jobs (job_id, alert_id, revision, input_sha256, aux_mode, state,"
            " created_at, updated_at, constraints, last_error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._new_id("job"), alert_id, revision, sha256_hex(text) if text else "", mode,
             store.JOB_SKIPPED if skip else store.JOB_PENDING, now, now, store.dumps(build_constraints(aux)), skip),
        )  # fmt: skip

    def wake(self) -> None:
        self._wake.set()

    # ------------------------------------------------------------------ worker

    async def run(self) -> None:
        self._running = True
        while self._running:
            try:
                await self.run_once()
            except Exception:  # pragma: no cover
                log.exception("AUX worker iteration failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._running = False
        self._wake.set()

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(follow_redirects=False, trust_env=False)
        return self._client

    async def run_once(self) -> int:
        """Process the jobs that are due, one after the other. Returns jobs finished."""
        if self.settings.get("aux.mode") == MODE_DISABLED:
            return 0
        done = 0
        while True:
            now = time.monotonic()
            rows = self.db.query(
                "SELECT * FROM processor_jobs WHERE state = ? ORDER BY created_at, job_id LIMIT 20",
                (store.JOB_PENDING,),
            )
            due = [r for r in rows if self._next_try.get(r["job_id"], 0.0) <= now]
            if not due:
                return done
            if await self._process(due[0]):
                done += 1
            else:
                return done

    async def _process(self, job) -> bool:
        """Returns True when the job reached a final state."""
        aux = self.settings.section("aux")
        job_id, alert_id, revision = job["job_id"], job["alert_id"], job["revision"]
        row = store.revision_row(self.db, alert_id, revision)
        if row is None or not row["original_text"]:
            self._finish(job_id, store.JOB_FAILED, "revision or text not found")
            return True
        envelope = store.loads(row["envelope"])
        constraints = store.loads(job["constraints"], {}) or build_constraints(aux)
        request = build_request(job_id, envelope, constraints)
        problems = self.contracts.errors(PROCESSOR_REQUEST, request)
        if problems:
            self._finish(job_id, store.JOB_FAILED, f"request invalid: {problems[0]}")
            return True

        attempts = job["attempts"] + 1
        with self.db.write() as conn:
            conn.execute(
                "UPDATE processor_jobs SET state = ?, attempts = ?, updated_at = ? WHERE job_id = ?",
                (store.JOB_RUNNING, attempts, rfc3339_ms(self._wall()), job_id),
            )

        started = time.monotonic()
        http_status: int | None = None
        body: Any = None
        error: str | None = None
        try:
            response = await self._http().post(
                aux["url"],
                json=request,
                timeout=httpx.Timeout(float(aux["timeout_s"]), connect=min(5.0, float(aux["timeout_s"]))),
            )
            http_status = response.status_code
            if len(response.content) > MAX_RESPONSE_BYTES:
                error = "response too large"
            elif http_status == 200:
                try:
                    body = response.json()
                except ValueError:
                    error = "response is not JSON"
            else:
                error = f"HTTP {http_status}"
        except httpx.TimeoutException:
            error = f"timeout after {aux['timeout_s']} s"
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
        runtime_ms = int((time.monotonic() - started) * 1000)

        if body is None:
            # Transport problem: limited retries, then a visible failure. The original is untouched.
            self.last_error = redact(error or "no response")
            final = attempts >= int(aux["max_attempts"]) or (http_status is not None and 400 <= http_status < 500)
            self._record(job_id, http_status, None, None, False, [self.last_error], "transport_error", runtime_ms, None)
            if final:
                self._finish(job_id, store.JOB_FAILED, self.last_error)
                return True
            self._next_try[job_id] = time.monotonic() + min(30.0, 2.0**attempts)
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE processor_jobs SET state = ?, last_error = ?, updated_at = ? WHERE job_id = ?",
                    (store.JOB_PENDING, self.last_error, rfc3339_ms(self._wall()), job_id),
                )
            return False

        errors = validate_response(self.contracts, body, job_id, revision, row["original_text"], constraints)
        valid = not errors
        stale = store.current_revision(self.db, alert_id) != revision
        status = body.get("status") if isinstance(body, dict) else None
        mode = self.settings.get("aux.mode")
        if not valid:
            disposition = "rejected"
        elif stale:
            disposition = "archived_stale"  # never deliver a result for an outdated revision
        elif mode == MODE_SHADOW or job["aux_mode"] == MODE_SHADOW:
            disposition = "shadow"
        elif status not in aux["forward_statuses"]:
            disposition = "local_only"
        else:
            disposition = "forwarded"

        enriched_event_id = None
        if disposition == "forwarded":
            enriched_event_id = self._new_id("event")
            enriched = build_enriched(envelope, body, enriched_event_id, self._wall(), self._time_quality())
            problems = self.contracts.errors(ENVELOPE, enriched)
            if problems:
                disposition, errors, enriched_event_id = "rejected", [f"enriched envelope invalid: {problems[0]}"], None
        self.last_result_at = self._wall()
        self.last_error = None if valid else "; ".join(errors[:2])

        with self.db.write() as conn:
            self._record(job_id, http_status, body, status, valid, errors, disposition, runtime_ms,
                         enriched_event_id, conn)  # fmt: skip
            if enriched_event_id:
                # Re-check inside the transaction: a revision may have arrived meanwhile.
                current = conn.execute(
                    "SELECT current_revision FROM alert_instances WHERE alert_id = ?", (alert_id,)
                ).fetchone()
                if current is None or current[0] != revision:
                    conn.execute(
                        "UPDATE processor_results SET disposition = 'archived_stale', enriched_event_id = NULL"
                        " WHERE job_id = ? AND enriched_event_id = ?",
                        (job_id, enriched_event_id),
                    )
                    enriched_event_id = None
                else:
                    payload, digest = serialise(enriched)
                    store.insert_outbox(
                        conn, enriched_event_id, alert_id, revision, "warning.enriched", payload, digest,
                        rfc3339_ms(self._wall()),
                    )  # fmt: skip
            conn.execute(
                "UPDATE processor_jobs SET state = ?, last_error = ?, updated_at = ? WHERE job_id = ?",
                (store.JOB_DONE if valid else store.JOB_FAILED, None if valid else "; ".join(errors[:3]),
                 rfc3339_ms(self._wall()), job_id),
            )  # fmt: skip
        if enriched_event_id:
            self._on_enriched()
        return True

    def _record(self, job_id: str, http_status: int | None, body: Any, status: str | None, valid: bool,
                errors: list[str], disposition: str, runtime_ms: int, enriched_event_id: str | None,
                conn: sqlite3.Connection | None = None) -> None:  # fmt: skip
        summary = body.get("summary") if isinstance(body, dict) and isinstance(body.get("summary"), str) else None
        values = (
            job_id, rfc3339_ms(self._wall()), http_status, store.dumps(body) if body is not None else None,
            status if isinstance(status, str) else None, int(valid), store.dumps(errors), disposition, summary,
            utf8_len(summary) if summary is not None else None, runtime_ms, enriched_event_id,
        )  # fmt: skip
        sql = (
            "INSERT INTO processor_results (job_id, received_at, http_status, response, status, valid, errors,"
            " disposition, summary, summary_utf8_bytes, runtime_ms, enriched_event_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        if conn is not None:
            conn.execute(sql, values)
        else:
            with self.db.write() as own:
                own.execute(sql, values)

    def _finish(self, job_id: str, state: str, error: str | None) -> None:
        with self.db.write() as conn:
            conn.execute(
                "UPDATE processor_jobs SET state = ?, last_error = ?, updated_at = ? WHERE job_id = ?",
                (state, error, rfc3339_ms(self._wall()), job_id),
            )

    def status(self) -> dict[str, Any]:
        counts = {
            r["state"]: r["n"] for r in self.db.query("SELECT state, COUNT(*) AS n FROM processor_jobs GROUP BY state")
        }
        return {
            "mode": self.settings.get("aux.mode"),
            "url": self.settings.get("aux.url"),
            "jobs": counts,
            "last_error": self.last_error,
            "last_result_at": rfc3339_ms(self.last_result_at) if self.last_result_at else None,
        }
