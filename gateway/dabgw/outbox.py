"""Delivery of the outbox to the bot: at least once, in order per warning instance.

* An event stays ``pending`` until the bot acknowledged that it stored exactly
  this ``event_id``. The acknowledgement is checked, not assumed.
* Per ``alert_id`` only the oldest pending event is in flight, so the bot sees
  revisions in order. Different warning instances are delivered in parallel
  and do not block each other; reception never waits for delivery.
* Retries use the same payload and the same ``event_id`` (idempotency key).
  Back-off 1, 2, 4 ... up to ``bot.retry_max_s`` plus jitter; ``Retry-After``
  is honoured.
* 400/413/422 end in the dead letter state with the reason - no endless retry.
  409 is archived as conflict for manual clarification. 401/403 raise an alarm
  and pause delivery until the configuration is corrected.
* A late delivery does not make an old warning new: the envelope keeps its
  original ``observed_at``; judging age and validity is the bot's job.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Callable

from . import store
from .contracts import INGEST_ACK, Contracts
from .db import Database
from .transport import INGEST_PATH, Reply, Transport
from .util import redact, rfc3339_ms
from datetime import datetime, timezone

log = logging.getLogger(__name__)

STATE_OK = "ok"
STATE_IDLE = "idle"
STATE_DISABLED = "disabled"
STATE_MISCONFIGURED = "misconfigured"
STATE_UNREACHABLE = "unreachable"
STATE_AUTH = "auth_error"
STATE_REJECTING = "rejecting"


class OutboxWorker:
    def __init__(
        self,
        db: Database,
        contracts: Contracts,
        transport_provider: Callable[[], tuple[Transport | None, str | None]],
        retry_max_s: float = 60.0,
        auth_retry_s: float = 60.0,
        parallel_alerts: int = 4,
        monotonic: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.db = db
        self.contracts = contracts
        self._provider = transport_provider
        self.retry_max_s = retry_max_s
        self.auth_retry_s = auth_retry_s
        self.parallel_alerts = max(1, parallel_alerts)
        self._monotonic = monotonic
        self._wall = wall
        self._jitter = jitter

        self._next_try: dict[str, float] = {}  # event_id -> monotonic
        self._global_failures = 0
        self._global_next = 0.0
        self._auth_blocked_until = 0.0
        self._wake = asyncio.Event()
        self._running = False

        self.state = STATE_IDLE
        self.state_detail: str | None = None
        self.last_success_at: datetime | None = None
        self.last_attempt_at: datetime | None = None
        self.unreachable_since: datetime | None = None

    # ------------------------------------------------------------------ control

    def wake(self) -> None:
        self._wake.set()

    def wake_threadsafe(self, loop: asyncio.AbstractEventLoop) -> None:
        loop.call_soon_threadsafe(self._wake.set)

    def reset_backoff(self) -> None:
        """After a configuration change: try again right away."""
        self._next_try.clear()
        self._global_failures = 0
        self._global_next = 0.0
        self._auth_blocked_until = 0.0
        self.wake()

    def stop(self) -> None:
        self._running = False
        self._wake.set()

    async def run(self) -> None:
        self._running = True
        while self._running:
            try:
                await self.run_once()
            except Exception:  # pragma: no cover - the worker must survive anything
                log.exception("outbox worker iteration failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------ delivery

    def _backoff(self, attempts: int) -> float:
        base = min(self.retry_max_s, float(2 ** max(0, min(attempts - 1, 16))))
        return base * (1.0 + 0.25 * self._jitter())

    def _heads(self) -> list:
        """Oldest pending event of every warning instance."""
        return self.db.query(
            "SELECT o.* FROM outbox o WHERE o.state = ? AND o.seq = ("
            " SELECT MIN(i.seq) FROM outbox i WHERE i.alert_id = o.alert_id AND i.state = ?)"
            " ORDER BY o.seq LIMIT 200",
            (store.OUTBOX_PENDING, store.OUTBOX_PENDING),
        )

    async def run_once(self) -> int:
        """Deliver what is due. Returns the number of events acknowledged."""
        transport, problem = self._provider()
        if transport is None:
            self.state = STATE_DISABLED if problem == "disabled" else STATE_MISCONFIGURED
            self.state_detail = problem
            return 0
        delivered = 0
        while True:
            now = self._monotonic()
            if now < self._auth_blocked_until or now < self._global_next:
                return delivered
            due = [row for row in self._heads() if self._next_try.get(row["event_id"], 0.0) <= now]
            if not due:
                if self.state not in (STATE_UNREACHABLE, STATE_AUTH, STATE_REJECTING):
                    self.state, self.state_detail = STATE_OK if self.last_success_at else STATE_IDLE, None
                return delivered
            batch = due[: self.parallel_alerts]
            results = await asyncio.gather(*(self._deliver(transport, row) for row in batch))
            delivered += sum(1 for r in results if r)
            if not any(results):
                # Nothing got through in this round; wait for timers instead of spinning.
                return delivered

    async def _deliver(self, transport: Transport, row) -> bool:
        event_id = row["event_id"]
        reply = await transport.post(INGEST_PATH, row["payload"].encode("utf-8"))
        now_wall = self._wall()
        self.last_attempt_at = now_wall
        attempts = row["attempts"] + 1
        outcome, new_state, error = self._classify(reply, event_id)

        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO delivery_attempts (event_id, at, duration_ms, http_status, outcome, error, response)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event_id, rfc3339_ms(now_wall), reply.duration_ms, reply.status, outcome,
                 redact(error) if error else None, redact(reply.body[:1000]) if reply.body else None),
            )  # fmt: skip
            conn.execute(
                "UPDATE outbox SET attempts = ?, last_http_status = ?, last_error = ?, state = ?,"
                " delivered_at = CASE WHEN ? = 'delivered' THEN ? ELSE delivered_at END WHERE event_id = ?",
                (attempts, reply.status, redact(error) if error else None, new_state, new_state,
                 rfc3339_ms(now_wall), event_id),
            )  # fmt: skip

        mono = self._monotonic()
        if outcome == "delivered":
            self._next_try.pop(event_id, None)
            self._global_failures = 0
            self._global_next = 0.0
            self.last_success_at = now_wall
            self.unreachable_since = None
            self.state, self.state_detail = STATE_OK, None
            return True
        if outcome == "unreachable":
            # The target as a whole is down: one back-off for everything, not one per event.
            self._global_failures += 1
            self._global_next = mono + self._backoff(self._global_failures)
            self.unreachable_since = self.unreachable_since or now_wall
            self.state, self.state_detail = STATE_UNREACHABLE, redact(error or "")
        elif outcome == "auth":
            self._auth_blocked_until = mono + self.auth_retry_s
            self.state, self.state_detail = STATE_AUTH, f"HTTP {reply.status}: Token oder gateway_id wird abgelehnt"
            log.error("bot rejects the gateway credentials (HTTP %s); delivery paused", reply.status)
        elif outcome == "retry":
            delay = self._backoff(attempts)
            if reply.retry_after_s is not None:
                delay = max(delay, reply.retry_after_s)
            self._next_try[event_id] = mono + delay
            self.state, self.state_detail = STATE_REJECTING, redact(error or f"HTTP {reply.status}")
        else:  # dead_letter, conflict
            self._next_try.pop(event_id, None)
            log.error("event %s ended as %s: %s", event_id, new_state, error)
        return False

    def _classify(self, reply: Reply, event_id: str) -> tuple[str, str, str | None]:
        """-> (outcome, new outbox state, error text)"""
        status = reply.status
        if status is None:
            return "unreachable", store.OUTBOX_PENDING, reply.error or "no response"
        if status in (200, 201):
            ack = reply.json()
            problems = self.contracts.errors(INGEST_ACK, ack) if isinstance(ack, dict) else ["no JSON object"]
            if problems:
                return "retry", store.OUTBOX_PENDING, f"invalid acknowledgement: {problems[0]}"
            if ack["event_id"] != event_id:
                return "retry", store.OUTBOX_PENDING, "acknowledgement belongs to another event_id"
            return "delivered", store.OUTBOX_DELIVERED, None
        if status in (400, 413, 422):
            return "dead_letter", store.OUTBOX_DEAD, f"HTTP {status}: {reply.body[:300]}"
        if status == 409:
            return "conflict", store.OUTBOX_CONFLICT, f"HTTP 409: {reply.body[:300]}"
        if status in (401, 403):
            return "auth", store.OUTBOX_PENDING, f"HTTP {status}"
        # 429, 5xx and anything unexpected (wrong path, proxy answer): keep and retry.
        return "retry", store.OUTBOX_PENDING, f"HTTP {status}: {reply.body[:200]}"

    # ------------------------------------------------------------------ operator actions

    def requeue(self, event_id: str) -> bool:
        """Put a dead letter or conflict back into the queue (after the cause was fixed)."""
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE outbox SET state = ?, last_error = 'requeued by operator' WHERE event_id = ? AND state IN (?, ?)",
                (store.OUTBOX_PENDING, event_id, store.OUTBOX_DEAD, store.OUTBOX_CONFLICT),
            )
        self._next_try.pop(event_id, None)
        self.wake()
        return cur.rowcount == 1

    def set_aside(self, event_id: str | None = None) -> int:
        """Mark one or all dead letters and conflicts as dealt with.

        Nothing is deleted and nothing is sent: the record stays as it is, only the
        open point for the operator disappears. Returns the number of events changed.
        """
        sql = "UPDATE outbox SET state = ? WHERE state IN (?, ?)"
        params: list = [store.OUTBOX_SET_ASIDE, store.OUTBOX_DEAD, store.OUTBOX_CONFLICT]
        if event_id is not None:
            sql += " AND event_id = ?"
            params.append(event_id)
        with self.db.write() as conn:
            cur = conn.execute(sql, params)
        return cur.rowcount

    def status(self) -> dict:
        counts = store.outbox_counts(self.db)
        oldest = self.db.scalar("SELECT MIN(created_at) FROM outbox WHERE state = ?", (store.OUTBOX_PENDING,))
        return {
            "state": self.state,
            "detail": self.state_detail,
            "pending": counts[store.OUTBOX_PENDING],
            "delivered": counts[store.OUTBOX_DELIVERED],
            "dead_letter": counts[store.OUTBOX_DEAD],
            "conflict": counts[store.OUTBOX_CONFLICT],
            "set_aside": counts[store.OUTBOX_SET_ASIDE],
            "oldest_pending_at": oldest,
            "last_success_at": rfc3339_ms(self.last_success_at) if self.last_success_at else None,
            "last_attempt_at": rfc3339_ms(self.last_attempt_at) if self.last_attempt_at else None,
            "unreachable_since": rfc3339_ms(self.unreachable_since) if self.unreachable_since else None,
        }
