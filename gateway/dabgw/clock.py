"""Clocks and identifiers.

Wall clock time is used for timestamps only, never for timeouts: liveness and
state machine timers run on the monotonic clock so that a missing or jumping
NTP source cannot end or extend an alert. Replay replaces both with a virtual
clock and deterministic identifiers so that a fixture always produces the same
semantic result.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone

TIME_SYNCED = "synced"
TIME_BROADCAST_VALIDATED = "broadcast_validated"
TIME_UNCERTAIN = "uncertain"

BROADCAST_TOLERANCE_S = 5.0
"""Largest difference between system time and the DAB ensemble time (FIG 0/10)
for which the system time counts as validated by the broadcast."""


class Clock:
    """Live clock."""

    def __init__(self) -> None:
        self._sync_checked_at = -1e9
        self._synced: bool | None = None
        self._broadcast_delta_s: float | None = None
        self._broadcast_checked_mono = -1e9

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()

    # -- time quality -------------------------------------------------------

    def note_broadcast_time(self, broadcast_utc: datetime) -> None:
        """Compare the system clock with a freshly received FIG 0/10.

        The system clock is never set from RF data; the comparison only feeds
        the ``time_quality`` statement.
        """
        self._broadcast_delta_s = (self.now() - broadcast_utc).total_seconds()
        self._broadcast_checked_mono = self.monotonic()

    def broadcast_delta_s(self) -> float | None:
        if self.monotonic() - self._broadcast_checked_mono > 120:
            return None
        return self._broadcast_delta_s

    def _system_synced(self) -> bool:
        if self.monotonic() - self._sync_checked_at < 30 and self._synced is not None:
            return self._synced
        self._sync_checked_at = self.monotonic()
        self._synced = _read_system_sync_state()
        return self._synced

    def time_quality(self) -> str:
        if self._system_synced():
            return TIME_SYNCED
        delta = self.broadcast_delta_s()
        if delta is not None and abs(delta) <= BROADCAST_TOLERANCE_S:
            return TIME_BROADCAST_VALIDATED
        return TIME_UNCERTAIN


def _read_system_sync_state() -> bool:
    """True when the kernel reports a disciplined clock.

    ``DABGW_TIME_SYNCED`` overrides the detection (useful where the container
    cannot see the host's time daemon).
    """
    forced = os.environ.get("DABGW_TIME_SYNCED")
    if forced is not None:
        return forced.strip().lower() in ("1", "true", "yes")
    for path in ("/run/systemd/timesync/synchronized", "/host/run/systemd/timesync/synchronized"):
        if os.path.exists(path):
            return True
    try:
        out = subprocess.run(
            ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
            capture_output=True, text=True, timeout=2, check=False,
        ).stdout.strip()  # fmt: skip
        return out == "yes"
    except (OSError, subprocess.SubprocessError):
        return False


class VirtualClock(Clock):
    """Replay clock: starts at a fixture defined instant and only moves when told."""

    def __init__(self, start: datetime, time_quality: str = TIME_UNCERTAIN) -> None:
        super().__init__()
        self._start = start.astimezone(timezone.utc)
        self._offset = 0.0
        self._quality = time_quality

    def advance_to(self, offset_s: float) -> None:
        if offset_s > self._offset:
            self._offset = offset_s

    def now(self) -> datetime:
        return self._start + timedelta(seconds=self._offset)

    def monotonic(self) -> float:
        return self._offset

    def time_quality(self) -> str:
        return self._quality


class IdGenerator:
    def new(self, kind: str) -> str:  # noqa: ARG002 - kind only matters for replay
        return str(uuid.uuid4())


class DeterministicIds(IdGenerator):
    """UUIDv5 sequence derived from a seed (fixture name and hash)."""

    def __init__(self, seed: str) -> None:
        self._namespace = uuid.uuid5(uuid.NAMESPACE_URL, f"urn:meshhessen:dabgw:replay:{seed}")
        self._counters: dict[str, int] = {}

    def new(self, kind: str) -> str:
        n = self._counters.get(kind, 0) + 1
        self._counters[kind] = n
        return str(uuid.uuid5(self._namespace, f"{kind}:{n}"))
