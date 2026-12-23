"""The receive pipeline of one receiver: FIB -> FIG -> signalling -> warning instance.

The pipeline is synchronous and has no I/O besides the database. A decoder
adapter (live) or the replay source (fixtures) pushes data into it:

    feed_fib()          every FIB with valid CRC
    feed_backend()      periodic backend status (SNR, CRC error counter, ...)
    feed_dls()          a dynamic label reception
    feed_journaline()   the current Journaline objects
    tick()              timers

Reception state is derived here and only here. It is reported to the operator
and to the bot as receiver status; it never ends or changes a warning.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from . import DECODER_ADAPTER_NAME, __version__, store
from .artifacts import ArtifactStore, FicRecorder
from .clock import Clock, IdGenerator
from .config import Settings
from .contracts import Contracts
from .db import Database
from .envelope import SourceContext
from .ews_tracker import EwsTracker
from .fic.fib import FicDecoder
from .lifecycle import FLAG_FUNCTION_TEST, AlertLifecycle, AlertState, ReceiverContext
from .relevance import Region
from .util import BAND_III_HZ, hex_id, rfc3339, rfc3339_ms

log = logging.getLogger(__name__)

FIC_LOST_AFTER_S = 3.0
STARTING_GRACE_S = 30.0
WINDOW_S = 10.0
DEGRADED_CRC_RATIO = 0.10


# Ranges of the reception block in the warning envelope (contracts/schema).
MEASUREMENT_LIMITS = {
    "snr_db": (-50.0, 100.0),
    "signal_dbfs": (-200.0, 0.0),
    "frequency_offset_hz": (-1_000_000.0, 1_000_000.0),
    "gain_db": (-20.0, 100.0),
}


class Pipeline:
    def __init__(
        self,
        db: Database,
        contracts: Contracts,
        settings: Settings,
        clock: Clock,
        ids: IdGenerator,
        mode: str,
        origin: str,
        backend_name: str = "unknown",
        backend_version: str = "unknown",
        data_dir: Path | None = None,
        channel: str | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.clock = clock
        self.mode = mode
        self.origin = origin
        self.boot_id = ids.new("boot")
        self.started_mono = clock.monotonic()
        self.started_at = clock.now()
        # An empty channel means "not known" (raw recordings, simulation); nothing is assumed then.
        self.channel = (channel if channel is not None else settings.get("decoder.channel")) or None
        self.backend_name = backend_name
        self.backend_version = backend_version
        self.gateway_id = settings.get("gateway.gateway_id")

        self.fic = FicDecoder()
        asa = settings.section("asa")
        self.tracker = EwsTracker(asa["confirmations"], asa["incomplete_set_grace_s"])

        with db.write() as conn:
            self.receiver_id = store.insert_receiver(
                conn,
                {
                    "boot_id": self.boot_id,
                    "started_at": rfc3339_ms(self.started_at),
                    "mode": mode,
                    "gateway_id": self.gateway_id,
                    "software_version": __version__,
                    "origin": origin,
                    "decoder_name": DECODER_ADAPTER_NAME,
                    "decoder_version": self._decoder_version(),
                    "channel": self.channel,
                    "frequency_hz": BAND_III_HZ.get(str(self.channel or "").upper()),
                },
            )

        self.source = SourceContext(
            gateway_id=self.gateway_id,
            mode=mode,
            channel=self.channel,
            frequency_hz=BAND_III_HZ.get(str(self.channel or "").upper()),
            decoder_name=DECODER_ADAPTER_NAME,
            decoder_version=self._decoder_version(),
            decoder_commit=None,
        )
        rel = settings.section("relevance")
        try:
            region = Region.load(rel["region_file"], rel["region_name"])
        except (OSError, ValueError) as exc:
            log.error("region of interest could not be loaded (%s); using the bundled bounding box", exc)
            region = Region(None, rel["region_name"])
        self.lifecycle = AlertLifecycle(
            db, contracts, clock, ids,
            ReceiverContext(
                receiver_id=self.receiver_id,
                source=self.source,
                origin=origin,
                ensemble=lambda: self.fic.ensemble,
                reception=self.reception_snapshot,
                preferred_service=self.monitored_service,
            ),
            asa, region, settings.get("bot.max_request_bytes"),
        )  # fmt: skip

        rec = settings.section("recording")
        self.artifacts: ArtifactStore | None = None
        self.fic_recorder: FicRecorder | None = None
        if data_dir is not None:
            self.artifacts = ArtifactStore(
                db, data_dir, clock, rec["artifact_quota_mb"], DECODER_ADAPTER_NAME, self._decoder_version(), origin
            )
            self.fic_recorder = FicRecorder(
                self.artifacts, clock, rec["fic_pre_s"], rec["fic_post_s"], rec["fic_max_s"], rec["fic_enabled"]
            )
            self.lifecycle.on_open.append(lambda s: self.fic_recorder.start(s.alert_id))
            self.lifecycle.on_end.append(lambda s: self.fic_recorder.stop(s.alert_id))
            self.lifecycle.on_end.append(self._thin_out_function_test_recordings)
        try:
            marked = store.backfill_function_test(db, list(asa.get("function_test_codes") or []))
            if marked:
                log.info("marked %d stored warning instance(s) as ASA function test", marked)
        except Exception as exc:  # a reading aid; never a reason not to start
            log.warning("could not mark stored function test instances: %s", exc)

        # reception bookkeeping
        self.last_fib_mono: float | None = None
        self.last_fib_at: datetime | None = None
        self.last_asa_mono: float | None = None
        self.last_asa_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None
        self.fic_seen_since_mono: float | None = None
        self._window: deque[tuple[float, int, int]] = deque()  # (mono, ok, failed)
        self._ok_acc = 0
        self._failed_acc = 0
        self.total_ok = 0  # valid FIBs since start
        self.total_failed = 0  # FIBs with failed CRC since start (own check plus backend counter)
        self._crc_counter: int | None = None
        self.backend: dict[str, Any] = {}
        self.backend_at: datetime | None = None
        self.backend_mono: float | None = None
        self.backend_error: str | None = None
        self.maintenance = False
        self._bt_mono: float | None = None
        self._last_state: tuple[str, str] | None = None
        self._anomaly_budget = 20
        self._last_tick = clock.monotonic()
        self.last_tick_mono = clock.monotonic()  # liveness of the processing loop (health check)

        self.lifecycle.restore()
        self._event("receiver_started", {"boot_id": self.boot_id, "origin": origin, "mode": mode})

    def _decoder_version(self) -> str:
        return f"{__version__}+{self.backend_name}-{self.backend_version}"[:100]

    # ================================================================== input

    def set_backend_identity(self, name: str, version: str, hardware: str | None = None) -> None:
        if (name, version) == (self.backend_name, self.backend_version):
            return
        self.backend_name, self.backend_version = name, version
        self.source.decoder_version = self._decoder_version()
        with self.db.write() as conn:
            store.update_receiver(
                conn, self.receiver_id, {"decoder_version": self._decoder_version(), "hardware": hardware}
            )

    def feed_fib(self, fib: bytes) -> None:
        now = self.clock.monotonic()
        result = self.fic.feed(fib)
        if not result.crc_ok:
            self._failed_acc += 1
            self.total_failed += 1
            return
        self._ok_acc += 1
        self.total_ok += 1
        if self.last_fib_mono is None or now - self.last_fib_mono > FIC_LOST_AFTER_S:
            # Start or end of a reception gap: partial alert sets from before are worthless.
            self.tracker.reset()
            self.fic_seen_since_mono = now
            if self.last_fib_mono is not None:
                self._event("fic_resumed", {"gap_s": round(now - self.last_fib_mono, 1)})
        self.last_fib_mono, self.last_fib_at = now, self.clock.now()
        if self.fic_recorder is not None:
            self.fic_recorder.feed(fib)

        if result.time_updated and self.fic.ensemble.time is not None:
            self._bt_mono = now
            self.clock.note_broadcast_time(self.fic.ensemble.time.utc)
        if result.ensemble_changed:
            self._ensemble_changed()
        for anomaly in result.anomalies:
            self._anomaly(anomaly)

        if not result.ews:
            return
        self.last_asa_mono, self.last_asa_at = now, self.clock.now()
        second = self._broadcast_second(now)
        for fig in result.ews:
            for obs in self.tracker.feed(fig, now, second):
                if obs.kind == "heartbeat":
                    self.last_heartbeat_at = self.clock.now()
                if self.fic.ensemble.eid is None:
                    continue  # the ensemble is not identified yet; the signalling repeats
                self.lifecycle.handle(obs)
        while self.tracker.anomalies:
            self._anomaly(self.tracker.anomalies.pop(0)[1])

    def feed_crc_errors(self, total: int) -> None:
        """Running counter of FIBs with failed CRC as reported by the backend."""
        if self._crc_counter is not None and total >= self._crc_counter:
            self._failed_acc += total - self._crc_counter
            self.total_failed += total - self._crc_counter
        self._crc_counter = total

    def _thin_out_function_test_recordings(self, state: AlertState) -> None:
        """The function test repeats every five minutes. Its recordings would fill the quota
        within two days and push out the recordings of real warnings, so only the latest
        few are kept. The instances and their raw FIGs stay."""
        if FLAG_FUNCTION_TEST not in state.flags or self.artifacts is None:
            return
        keep = max(1, int(self.settings.get("recording.function_test_keep")))
        try:
            older = [r["alert_id"] for r in self.db.query(
                "SELECT alert_id FROM alert_instances WHERE flags LIKE ? ORDER BY first_seen_at DESC LIMIT -1 OFFSET ?",
                (store.FUNCTION_TEST_LIKE, keep),
            )]  # fmt: skip
            if older:
                self.artifacts.delete_for_alerts(older, "function_test_superseded")
        except Exception as exc:  # housekeeping must never disturb the alert handling
            log.warning("could not thin out function test recordings: %s", exc)

    def feed_backend(self, status: dict[str, Any] | None, error: str | None = None) -> None:
        """Backend status sample: snr_db, frequency_offset_hz, gain_db, synced, signal_dbfs.

        Measurements come from a third-party decoder. A value outside the range the
        contract allows is dropped here (and named in ``implausible``), so that a
        diagnostic number can never make a warning event invalid.
        """
        self.backend_error = error
        if status is not None:
            status = dict(status)
            implausible = []
            for key, (low, high) in MEASUREMENT_LIMITS.items():
                value = status.get(key)
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
                        or not low <= value <= high:
                    implausible.append(f"{key}={value!r}"[:60])
                    status[key] = None
            status["implausible"] = implausible
            self.backend = status
            self.backend_at = self.clock.now()
            self.backend_mono = self.clock.monotonic()

    def feed_dls(self, sid: int, label: str, language_code: int | None = None) -> None:
        self.lifecycle.on_dls(sid, label, language_code)

    def feed_journaline(self, objects: list[dict]) -> None:
        self.lifecycle.on_journaline(objects)

    def note_monitoring(self, sids: set[int]) -> None:
        self.lifecycle.note_dls_monitoring(sids)

    def tick(self) -> None:
        now = self.clock.monotonic()
        self.last_tick_mono = now
        self._window.append((now, self._ok_acc, self._failed_acc))
        self._ok_acc = self._failed_acc = 0
        while self._window and now - self._window[0][0] > WINDOW_S:
            self._window.popleft()
        for obs in self.tracker.tick(now):
            if self.fic.ensemble.eid is not None:
                self.lifecycle.handle(obs)
        self.lifecycle.tick()
        if self.fic_recorder is not None:
            self.fic_recorder.tick()
        state = (self.receiver_state(), self.asa_state())
        if state != self._last_state:
            self._event("reception_state", {"receiver_state": state[0], "asa_state": state[1]})
            self._last_state = state
        if now - self._last_tick > 60:
            self._anomaly_budget = 20
            self._last_tick = now

    def close(self) -> None:
        self.lifecycle.flush()
        if self.fic_recorder is not None:
            self.fic_recorder.close_all()
        with self.db.write() as conn:
            store.update_receiver(conn, self.receiver_id, {"stopped_at": rfc3339_ms(self.clock.now())})

    # ================================================================== derived state

    def monitored_service(self) -> int | None:
        """The ASA service selected by the operator (SId), or found by its label."""
        configured = str(self.settings.get("decoder.service_sid") or "")
        if configured:
            return int(configured, 16)
        wanted = str(self.settings.get("decoder.service_label") or "").strip().lower()
        if wanted:
            for sid, service in sorted(self.fic.ensemble.services.items()):
                if service.label and service.label.strip().lower() == wanted:
                    return sid
        return None

    def fic_flowing(self) -> bool:
        return self.last_fib_mono is not None and self.clock.monotonic() - self.last_fib_mono <= FIC_LOST_AFTER_S

    def fib_window(self) -> tuple[int, int, float]:
        """(valid FIBs, failed FIBs, window seconds) of the current measurement window."""
        if not self._window:
            return 0, 0, 0.0
        ok = sum(w[1] for w in self._window)
        failed = sum(w[2] for w in self._window)
        span = min(WINDOW_S, max(self.clock.monotonic() - self.started_mono, 0.0))
        return ok, failed, round(span, 1)

    def crc_error_ratio(self) -> float | None:
        ok, failed, _ = self.fib_window()
        return None if ok + failed == 0 else failed / (ok + failed)

    def receiver_state(self) -> str:
        if self.maintenance:
            return "maintenance"
        if self.fic_flowing():
            ratio = self.crc_error_ratio()
            return "degraded" if ratio is not None and ratio > DEGRADED_CRC_RATIO else "receiving"
        if self.backend_error:
            return "error"
        if self.last_fib_mono is None and self.clock.monotonic() - self.started_mono < STARTING_GRACE_S:
            return "starting"
        return "no_signal"

    def asa_state(self) -> str:
        if not self.fic_flowing():
            return "unknown"  # reception cannot be verified: neither "no alert" nor "alert"
        if self.lifecycle.alert_active():
            return "active"
        absent = float(self.settings.get("asa.ews_absent_s"))
        now = self.clock.monotonic()
        if self.last_asa_mono is not None and now - self.last_asa_mono <= absent:
            return "monitoring"
        if self.fic_seen_since_mono is not None and now - self.fic_seen_since_mono >= absent:
            return "not_detected"
        return "unknown"

    def reception_snapshot(self) -> dict | None:
        ok, failed, window = self.fib_window()
        fresh = self.backend_mono is not None and self.clock.monotonic() - self.backend_mono <= 15
        backend = self.backend if fresh else {}
        measured = self.backend_at if fresh else self.last_fib_at
        if not fresh and self.last_fib_at is None:
            return None
        return {
            "snr_db": backend.get("snr_db"),
            "signal_dbfs": backend.get("signal_dbfs"),
            "frequency_offset_hz": backend.get("frequency_offset_hz"),
            "gain_db": backend.get("gain_db"),
            "fib_crc_ok": ok if window else None,
            "fib_crc_failed": failed if window else None,
            "metric_window_s": window or None,
            "rf_locked": self.fic_flowing(),
            "measurement_at": rfc3339(measured) if measured else None,
        }

    def status(self) -> dict[str, Any]:
        ens = self.fic.ensemble
        ok, failed, window = self.fib_window()
        return {
            "mode": self.mode,
            "boot_id": self.boot_id,
            "started_at": rfc3339(self.started_at),
            "uptime_s": int(self.clock.monotonic() - self.started_mono),
            "receiver_state": self.receiver_state(),
            "asa_state": self.asa_state(),
            "channel": self.channel,
            "frequency_hz": BAND_III_HZ.get(str(self.channel or "").upper()),
            "ensemble_id": hex_id(ens.eid, 4),
            "ensemble_label": ens.label,
            "ecc": hex_id(ens.ecc, 2),
            "broadcast_time": rfc3339(ens.time.utc) if ens.time else None,
            "broadcast_delta_s": self.clock.broadcast_delta_s(),
            "time_quality": self.clock.time_quality(),
            "rf_locked": self.fic_flowing(),
            "fib_ok": ok,
            "fib_crc_failed": failed,
            "fib_window_s": window,
            "fib_crc_error_ratio": self.crc_error_ratio(),
            "last_valid_fib_at": rfc3339(self.last_fib_at) if self.last_fib_at else None,
            "last_asa_signal_at": rfc3339(self.last_asa_at) if self.last_asa_at else None,
            "last_heartbeat_at": rfc3339(self.last_heartbeat_at) if self.last_heartbeat_at else None,
            "last_alert_event_at": rfc3339(self.lifecycle.last_event_at) if self.lifecycle.last_event_at else None,
            "last_text_at": rfc3339(self.lifecycle.last_text_at) if self.lifecycle.last_text_at else None,
            "backend": dict(self.backend),
            "backend_at": rfc3339(self.backend_at) if self.backend_at else None,
            "backend_error": self.backend_error,
            "backend_name": self.backend_name,
            "backend_version": self.backend_version,
            "decoder_version": self._decoder_version(),
            "monitored_service": hex_id(self.monitored_service(), 4),
            "open_alerts": [
                {
                    "alert_id": s.alert_id, "scope": s.scope, "phase": s.phase, "state": s.state,
                    # lets the interface say "function test running" instead of "alert active"
                    "function_test": FLAG_FUNCTION_TEST in s.flags,
                }
                for s in self.lifecycle.active_instances()
            ],
            "tracker": vars(self.tracker.stats),
            "fig015_rejected": self.fic.fig015_rejected,
        }

    # ================================================================== internals

    def _broadcast_second(self, now: float) -> int | None:
        time = self.fic.ensemble.time
        if time is None or not time.has_seconds or self._bt_mono is None or now - self._bt_mono > 5:
            return None
        return int(time.utc.second + (now - self._bt_mono)) % 60

    def retune(self, channel: str) -> None:
        """The decoder is being tuned to another channel (operator action)."""
        channel = channel.upper()
        changed = channel != self.channel
        self.channel = channel
        self.source.channel = channel
        self.source.frequency_hz = BAND_III_HZ.get(channel)
        self.fic.reset()
        self.tracker.reset()
        self.last_asa_mono = None
        self.fic_seen_since_mono = None
        self._crc_counter = None
        with self.db.write() as conn:
            store.update_receiver(
                conn, self.receiver_id, {"channel": channel, "frequency_hz": BAND_III_HZ.get(channel)}
            )
        self._event("retune", {"channel": channel, "channel_changed": changed})

    def _ensemble_changed(self) -> None:
        ens = self.fic.ensemble
        self.lifecycle.on_ensemble(ens.eid)
        with self.db.write() as conn:
            store.update_receiver(
                conn, self.receiver_id,
                {"ensemble_id": hex_id(ens.eid, 4), "ensemble_label": ens.label, "ecc": hex_id(ens.ecc, 2)},
            )  # fmt: skip

    def _anomaly(self, text: str) -> None:
        if self._anomaly_budget <= 0:
            return
        self._anomaly_budget -= 1
        self._event("signalling_anomaly", {"detail": text[:400]})

    def _event(self, kind: str, detail: dict) -> None:
        with self.db.write() as conn:
            store.add_decoder_event(conn, self.receiver_id, rfc3339_ms(self.clock.now()), kind, detail)


def hook_instance_events(pipeline: Pipeline, on_open, on_end) -> None:
    """Let another component (audio capture) follow the opening and ending of alerts."""

    def opened(state: AlertState) -> None:
        on_open(state)

    def ended(state: AlertState) -> None:
        on_end(state)

    pipeline.lifecycle.on_open.append(opened)
    pipeline.lifecycle.on_end.append(ended)
