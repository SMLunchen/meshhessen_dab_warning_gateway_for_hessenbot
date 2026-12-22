"""Receiver telemetry to the bot (contract section 5.5).

A separate, lossy channel: the newest status replaces older ones, nothing is
queued, and a failure here never touches the delivery of warnings. Telemetry
stays in the LAN and is never meant for LoRa.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Callable

from . import __version__
from .contracts import RECEIVER_STATUS, SCHEMA_VERSION, Contracts
from .pipeline import Pipeline
from .transport import STATUS_PATH, Transport
from .util import canonical_json, rfc3339

log = logging.getLogger(__name__)


def build_status(pipeline: Pipeline, sequence: int, outbox_pending: int | None) -> dict[str, Any]:
    status = pipeline.status()
    snr = status["backend"].get("snr_db") if status["backend_at"] else None
    return {
        "schema_version": SCHEMA_VERSION,
        "gateway_id": pipeline.gateway_id,
        "mode": pipeline.mode,
        "observed_at": rfc3339(pipeline.clock.now()),
        "time_quality": pipeline.clock.time_quality(),
        "sequence": sequence,
        "boot_id": pipeline.boot_id,
        "receiver_state": status["receiver_state"],
        "channel": status["channel"],
        "ensemble_id": status["ensemble_id"],
        "rf_locked": status["rf_locked"],
        "snr_db": snr,
        "last_valid_fib_at": status["last_valid_fib_at"],
        "last_asa_signal_at": status["last_asa_signal_at"],
        "asa_state": status["asa_state"],
        "outbox_pending": outbox_pending,
        "uptime_s": status["uptime_s"],
        "software_version": __version__,
    }


class TelemetrySender:
    def __init__(
        self,
        pipeline: Pipeline,
        contracts: Contracts,
        transport_provider: Callable[[], tuple[Transport | None, str | None]],
        outbox_pending: Callable[[], int | None],
        interval_s: Callable[[], float],
    ) -> None:
        self.pipeline = pipeline
        self.contracts = contracts
        self._provider = transport_provider
        self._outbox_pending = outbox_pending
        self._interval = interval_s
        self.sequence = 0
        self.last_sent_at: datetime | None = None
        self.last_error: str | None = None
        self._running = False

    async def send_once(self) -> bool:
        transport, problem = self._provider()
        if transport is None:
            self.last_error = problem
            return False
        self.sequence += 1
        report = build_status(self.pipeline, self.sequence, self._outbox_pending())
        errors = self.contracts.errors(RECEIVER_STATUS, report)
        if errors:  # a bug on our side; do not send something invalid
            self.last_error = f"local schema validation failed: {errors[0]}"
            log.error("receiver status failed validation: %s", errors[:3])
            return False
        reply = await transport.post(STATUS_PATH, canonical_json(report).encode("utf-8"))
        if reply.status is not None and 200 <= reply.status < 300:
            self.last_sent_at = self.pipeline.clock.now()
            self.last_error = None
            return True
        self.last_error = reply.error or f"HTTP {reply.status}"
        return False

    async def run(self) -> None:
        self._running = True
        await asyncio.sleep(5)
        while self._running:
            try:
                await self.send_once()
            except Exception:  # pragma: no cover
                log.exception("telemetry failed")
            await asyncio.sleep(max(10.0, float(self._interval())))

    def stop(self) -> None:
        self._running = False
