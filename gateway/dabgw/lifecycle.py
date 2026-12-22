"""Warning instances: from confirmed signalling to immutable revisions.

Three things are kept strictly apart:

* reception state (is the FIC readable at all) - never changes a warning,
* the ASA signalling phase (pre-trigger, trigger, sustain, end) - a statement
  about the broadcast, never about the danger,
* the content (text, area, test status) - only what was actually received.

A warning instance (``alert_id``) is one alert message as defined by ETSI
TS 104 089: it starts with the Trigger phase, continues in the Sustain phase
and ends with the End phase. The Incident Identifier is reused by the
broadcaster, so it is an attribute of the instance and never its identity.

Rules that follow from the specification and from the development order:

* A Pre-trigger is recorded but nothing is published before the Trigger.
* A Trigger after a Sustain, or a Trigger with another SubChId, Stage or IId,
  is a new alert message and therefore a new instance.
* The End phase produces ``warning.transmission_ended``. It is not an
  all-clear. A heartbeat seen while an instance is still open proves that the
  End phase was missed; the event then says so.
* Loss of reception does nothing. An instance stays open until signalling
  proves that its message is over.
* Other-ensemble signalling creates instances without text and without an end
  event: only the Trigger phase of the other ensemble is ever visible here.
* After a restart, or after a long reception gap, an instance is only
  continued when the signalling matches and the gap is short. Otherwise a new
  instance is opened and marked instead of merging blindly.

Every change of content or of the signalled state is a new revision. The
revision, the instance row, the outbox entry and - when configured - the AUX
job are written in one transaction.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from . import store
from .contracts import ENVELOPE, Contracts
from .clock import Clock, IdGenerator, TIME_UNCERTAIN
from .db import Database
from .envelope import (
    AREA_CODED,
    AREA_ENSEMBLE,
    AREA_UNKNOWN,
    EVENT_OBSERVED,
    EVENT_TRANSMISSION_ENDED,
    EVENT_UPDATED,
    AlertFacts,
    SourceContext,
    build_envelope,
    serialise,
    signalled_test_status,
)
from .ews_tracker import SCOPE_OTHER, SCOPE_TUNED, Observation
from .fic.fib import EnsembleInfo
from .relevance import FUNCTION_TEST_NOTE, Region, is_function_test_area
from .text import (
    DAB_LANGUAGES,
    EMPTY,
    ORIGIN_DLS,
    ORIGIN_JOURNALINE,
    DlsCollector,
    JournalineCollector,
    TextSnapshot,
    choose,
    content_hints,
)
from .util import hex_id, parse_rfc3339, rfc3339_ms, sha256_hex, sid_hex

log = logging.getLogger(__name__)

STATE_PRE = "pre_trigger"
STATE_ACTIVE = "active"
STATE_ENDED = "ended"
STATE_LAPSED = "lapsed"
STATE_DISCARDED = "discarded"

PERSIST_INTERVAL_S = 5.0
FLAG_FUNCTION_TEST = "function_test"
END_REPEAT_WINDOW_S = 30.0  # repetitions of the End form still belong to the alert that ended
MAX_REVISIONS_PER_INSTANCE = 500
"""Runaway protection: an instance never produces more revisions than this."""


@dataclass
class AlertState:
    alert_id: str
    scope: str
    state: str
    phase: str
    eid: int | None
    ecc: int | None
    ensemble_label: str | None
    subchid: int | None
    other_eid: int | None
    stage: int | None
    iid: int | None
    service_id: int | None
    service_label: str | None
    area_scope: str
    area_complete: bool
    codes: tuple[str, ...]
    test_status: str
    first_seen: datetime
    last_seen: datetime
    last_seen_mono: float
    trigger_at: datetime | None = None
    ended_at: datetime | None = None
    ended_mono: float | None = None
    end_reason: str | None = None
    published: bool = False
    revision: int = 0
    text: TextSnapshot = EMPTY
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    raw_sha256: str | None = None
    relevance: str = "unknown"
    heartbeat_streak: int = 0
    restored: bool = False
    dls: DlsCollector | None = None
    journaline: JournalineCollector | None = None
    text_dirty_mono: float | None = None
    text_deadline_mono: float | None = None
    frames: dict[bytes, list] = field(default_factory=dict)
    persisted_mono: float = 0.0
    dirty: bool = False

    @property
    def identity(self) -> tuple:
        return (self.subchid, self.other_eid, self.stage, self.iid)


@dataclass
class ReceiverContext:
    """What the lifecycle needs to know about the receiver it is fed from."""

    receiver_id: int | None
    source: SourceContext
    origin: str
    ensemble: Callable[[], EnsembleInfo]
    reception: Callable[[], dict | None]
    preferred_service: Callable[[], int | None] = lambda: None


class AlertLifecycle:
    def __init__(
        self,
        db: Database,
        contracts: Contracts,
        clock: Clock,
        ids: IdGenerator,
        receiver: ReceiverContext,
        asa: dict[str, Any],
        region: Region | None = None,
        max_request_bytes: int = 262144,
    ) -> None:
        self.db = db
        self.contracts = contracts
        self.clock = clock
        self.ids = ids
        self.receiver = receiver
        self.cfg = asa
        self.region = region or Region()
        self.max_request_bytes = max_request_bytes

        self._te: AlertState | None = None
        self._pre: AlertState | None = None
        self._oe: dict[int, AlertState] = {}
        self._ended: list[AlertState] = []  # still collecting late text
        self._candidates: list[AlertState] = []  # restored from the database, not yet confirmed

        self._dls_hist: dict[int, list[tuple[float, str]]] = {}  # label changes per service
        self._dls_lang: dict[int, int | None] = {}
        self._dls_monitored_since: dict[int, float] = {}
        self._jl_last: dict[int, str] | None = None

        # Hooks, set by the runtime. ``in_transaction`` hooks run inside the commit.
        self.in_transaction: list[Callable[[sqlite3.Connection, dict, AlertState], None]] = []
        self.on_committed: list[Callable[[AlertState, str], None]] = []
        self.on_open: list[Callable[[AlertState], None]] = []
        self.on_end: list[Callable[[AlertState], None]] = []

        self.last_event_at: datetime | None = None
        self.last_text_at: datetime | None = None

        self._last_end: AlertState | None = None  # receives the repetitions of its End form
        self._stray_end_logged_mono: float | None = None
        self._stray_end_count = 0

    # ================================================================== queries

    def active_instances(self) -> list[AlertState]:
        out = [s for s in (self._te, self._pre) if s is not None]
        out.extend(self._oe.values())
        return out

    def alert_active(self) -> bool:
        return self._te is not None or bool(self._oe)

    def wanted_services(self) -> set[int]:
        """Services whose dynamic label is needed right now."""
        return {s.service_id for s in (self._te, self._pre) if s is not None and s.service_id is not None}

    # ================================================================== restart

    def restore(self) -> int:
        """Load instances that were open when the gateway stopped.

        They are not continued here. The first confirmed signalling decides
        whether an instance is continued, ended or left as it is.
        """
        rows = self.db.query(
            "SELECT * FROM alert_instances WHERE mode = ? AND gateway_id = ? AND state IN (?, ?)"
            " ORDER BY last_seen_at DESC",
            (self.receiver.source.mode, self.receiver.source.gateway_id, STATE_ACTIVE, STATE_PRE),
        )
        for row in rows:
            runtime = store.loads(row["runtime"], {})
            text = runtime.get("text") or {}
            state = AlertState(
                alert_id=row["alert_id"],
                scope=row["scope"],
                state=row["state"],
                phase=row["phase"],
                eid=int(row["ensemble_id"], 16) if row["ensemble_id"] else None,
                ecc=int(row["ecc"], 16) if row["ecc"] else None,
                ensemble_label=runtime.get("ensemble_label"),
                subchid=row["subchannel_id"],
                other_eid=int(row["other_ensemble_id"], 16) if row["other_ensemble_id"] else None,
                stage=row["stage_raw"],
                iid=row["incident_id"],
                service_id=int(row["service_id"], 16) if row["service_id"] else None,
                service_label=runtime.get("service_label"),
                area_scope=runtime.get("area_scope", AREA_UNKNOWN),
                area_complete=bool(runtime.get("area_complete", False)),
                codes=tuple(runtime.get("codes", [])),
                test_status=row["test_status"],
                first_seen=parse_rfc3339(row["first_seen_at"]),
                last_seen=parse_rfc3339(row["last_seen_at"]),
                last_seen_mono=self.clock.monotonic(),
                trigger_at=parse_rfc3339(row["trigger_at"]) if row["trigger_at"] else None,
                published=bool(row["published"]),
                revision=row["current_revision"],
                text=TextSnapshot(
                    text.get("text"), text.get("origin", "none"), text.get("status", "absent"),
                    text.get("language"), text.get("headline"), text.get("structure", {}),
                    tuple(text.get("notes", [])),
                ),  # fmt: skip
                flags=store.loads(row["flags"], []),
                notes=runtime.get("notes", []),
                raw_sha256=runtime.get("raw_sha256"),
                relevance=row["relevance"],
                restored=True,
            )
            if state.state == STATE_PRE or state.scope == SCOPE_OTHER:
                # Neither can be continued across a restart: a pre-trigger was never
                # published, an other-ensemble reference has no observable end.
                self._close_silently(state, STATE_LAPSED if state.scope == SCOPE_OTHER else STATE_DISCARDED,
                                     "gateway_restart")  # fmt: skip
                continue
            self._candidates.append(state)
        if self._candidates:
            log.info("restored %d open warning instance(s) from the database", len(self._candidates))
        return len(self._candidates)

    # ================================================================== signalling

    def on_ensemble(self, eid: int | None) -> None:
        """The tuned ensemble was identified or changed.

        Signalling of another ensemble says nothing about an alert that was open
        on the previous one: such instances are closed without an event.
        """
        if eid is None:
            return
        for name in ("_te", "_pre"):
            state = getattr(self, name)
            if state is not None and state.eid is not None and state.eid != eid:
                setattr(self, name, None)
                state.flags.append("end_not_observed")
                self._close_silently(state, STATE_LAPSED, "other_ensemble_tuned")
        for other_eid, state in list(self._oe.items()):
            if state.eid is not None and state.eid != eid:
                del self._oe[other_eid]
                self._close_silently(state, STATE_LAPSED, "other_ensemble_tuned")

    def handle(self, obs: Observation) -> None:
        if obs.kind == "heartbeat":
            self._on_heartbeat(obs)
        elif obs.kind == "pre_trigger":
            self._on_pre_trigger(obs)
        elif obs.kind == "trigger":
            self._on_trigger(obs)
        elif obs.kind == "sustain":
            self._on_sustain(obs)
        elif obs.kind == "end":
            self._on_end(obs)
        elif obs.kind == "oe_trigger":
            self._on_oe_trigger(obs)

    def _fresh(self, state: AlertState) -> bool:
        """May this instance be continued by matching signalling?"""
        window = float(self.cfg["resume_window_s"])
        if state.restored:
            if self.clock.time_quality() == TIME_UNCERTAIN:
                return False  # the age cannot be established without a trustworthy clock
            age = (self.clock.now() - state.last_seen).total_seconds()
            return 0 <= age <= window
        return self.clock.monotonic() - state.last_seen_mono <= window

    def _take_candidate(self, obs: Observation) -> AlertState | None:
        """Find a restored instance that this observation continues. Instances that
        provably belong to an earlier message are closed on the way."""
        eid = self.receiver.ensemble().eid
        match: AlertState | None = None
        for cand in list(self._candidates):
            if cand.eid != eid:
                self._candidates.remove(cand)
                self._close_silently(cand, STATE_LAPSED, "other_ensemble_tuned")
                continue
            same = cand.subchid == obs.subchid and (
                obs.kind in ("sustain", "end") or (cand.stage, cand.iid) == (obs.stage, obs.iid)
            )
            # A trigger continues only an instance that was still in its trigger phase.
            if same and obs.kind == "trigger" and cand.phase != "trigger":
                same = False
            self._candidates.remove(cand)
            if same and (self._fresh(cand) or obs.kind == "end"):
                cand.restored = False
                cand.last_seen_mono = self.clock.monotonic()
                match = cand
            elif same:
                # Same signalling, but too long ago to be sure it is the same message.
                cand.flags.append("end_not_observed")
                self._close_silently(cand, STATE_LAPSED, "not_resumable_after_gap")
                self._continuation_of = cand.alert_id
            else:
                # Only one alert message exists per ensemble: a different one proves the end.
                self._end(cand, "superseded_by_other_alert", observed=False)
        return match

    _continuation_of: str | None = None

    # ---------------------------------------------------------------- tuned ensemble

    def _on_pre_trigger(self, obs: Observation) -> None:
        pre = self._pre
        if pre is not None and pre.identity == (obs.subchid, None, obs.stage, obs.iid):
            self._touch(pre, obs)
            return
        if pre is not None:
            self._close_silently(pre, STATE_DISCARDED, "replaced_by_other_pre_trigger")
        self._pre = self._new_state(obs, SCOPE_TUNED, STATE_PRE, "pre_trigger")
        self._pre.notes.append(f"pre_trigger_sec:{obs.sec}")
        self._touch(self._pre, obs)
        self._persist(self._pre, event="pre_trigger_seen")
        self._fire(self.on_open, self._pre)

    def _on_trigger(self, obs: Observation) -> None:
        ident = (obs.subchid, None, obs.stage, obs.iid)
        te = self._te
        if te is not None:
            if te.identity == ident and te.phase == "trigger" and self._fresh(te):
                te.heartbeat_streak = 0
                self._touch(te, obs)
                self._update_area(te, obs)
                return
            if te.identity == ident and te.phase == "trigger":
                te.flags.append("end_not_observed")
                self._close_silently(te, STATE_LAPSED, "not_resumable_after_gap")
                self._continuation_of = te.alert_id
            else:
                self._end(te, "superseded_by_new_trigger", observed=False)
            self._te = None

        state = self._take_candidate(obs)
        if state is None and self._pre is not None and self._pre.identity == ident:
            state, self._pre = self._pre, None
        if state is None:
            state = self._new_state(obs, SCOPE_TUNED, STATE_ACTIVE, "trigger")
            self._fire(self.on_open, state)
        elif state.state == STATE_PRE:
            state.state = STATE_ACTIVE
            self._arm_text(state)  # the baseline is the label right before the trigger
        self._te = state
        state.phase = "trigger"
        state.trigger_at = state.trigger_at or self.clock.now()
        self._touch(state, obs)
        if not state.published:
            self._apply_area(state, obs)
            self._publish(state, EVENT_OBSERVED)
        else:
            self._update_area(state, obs)

    def _on_sustain(self, obs: Observation) -> None:
        te = self._te
        if te is not None:
            if te.subchid == obs.subchid and self._fresh(te):
                te.heartbeat_streak = 0
                self._touch(te, obs)
                if te.phase != "sustain":
                    te.phase = "sustain"
                    self._persist(te, event="phase_sustain")
                return
            if te.subchid == obs.subchid:
                te.flags.append("end_not_observed")
                self._close_silently(te, STATE_LAPSED, "not_resumable_after_gap")
                self._continuation_of = te.alert_id
            else:
                self._end(te, "superseded_by_other_alert", observed=False)
            self._te = None

        state = self._take_candidate(obs)
        if state is None:
            # Joined a running alert message: Stage, IId and area were never received.
            state = self._new_state(obs, SCOPE_TUNED, STATE_ACTIVE, "sustain")
            state.flags.append("joined_during_sustain")
            state.notes.append("joined_during_sustain: stage, incident and alert area were not received")
            self._fire(self.on_open, state)
        self._te = state
        state.phase = "sustain"
        self._touch(state, obs)
        if not state.published:
            self._publish(state, EVENT_OBSERVED)
        else:
            self._persist(state, event="phase_sustain")

    def _on_end(self, obs: Observation) -> None:
        te = self._te
        if te is None:
            te = self._take_candidate(obs)
        if te is None or te.subchid != obs.subchid:
            self._on_end_repeated(obs)
            return
        self._touch(te, obs)
        self._te = None
        self._end(te, "end_phase", observed=True)
        self._last_end = te
        self._stray_end_logged_mono = None

    def _on_end_repeated(self, obs: Observation) -> None:
        """The End form is repeated for a while (about 2 s in the field).

        Repetitions belong to the alert that just ended: they are counted with its
        raw frames and are no event of their own. An End with no alert before it is
        logged once per minute, not once per frame.
        """
        now = self.clock.monotonic()
        last = self._last_end
        if last is not None and last.subchid == obs.subchid and last.ended_mono is not None \
                and now - last.ended_mono <= END_REPEAT_WINDOW_S:
            self._record_frames(last, obs)
            last.dirty = True
            return
        if self._stray_end_logged_mono is None or now - self._stray_end_logged_mono >= 60.0:
            self._event("end_without_instance", {"subchid": obs.subchid, "suppressed_since_last": self._stray_end_count})
            self._stray_end_logged_mono, self._stray_end_count = now, 0
        else:
            self._stray_end_count += 1

    def _on_heartbeat(self, obs: Observation) -> None:
        """The heartbeat is only sent while no alert is signalled at all."""
        need = int(self.cfg["heartbeat_close_confirmations"])
        te = self._te
        if te is not None:
            te.heartbeat_streak += 1
            if te.heartbeat_streak >= need:
                self._te = None
                self._end(te, "heartbeat_after_missing_end", observed=False)
        for cand in list(self._candidates):
            cand.heartbeat_streak += 1
            if cand.heartbeat_streak >= need:
                self._candidates.remove(cand)
                if cand.eid == self.receiver.ensemble().eid:
                    self._end(cand, "heartbeat_after_missing_end", observed=False)
                else:
                    self._close_silently(cand, STATE_LAPSED, "other_ensemble_tuned")
        for eid, oe in list(self._oe.items()):
            oe.heartbeat_streak += 1
            if oe.heartbeat_streak >= need:
                del self._oe[eid]
                self._close_silently(oe, STATE_LAPSED, "oe_trigger_signalling_ended")

    # ---------------------------------------------------------------- other ensembles

    def _on_oe_trigger(self, obs: Observation) -> None:
        assert obs.other_eid is not None
        oe = self._oe.get(obs.other_eid)
        ident = (None, obs.other_eid, obs.stage, obs.iid)
        if oe is not None and oe.identity == ident:
            oe.heartbeat_streak = 0
            self._touch(oe, obs)
            self._update_area(oe, obs)
            return
        if oe is not None:
            self._close_silently(oe, STATE_LAPSED, "superseded_by_other_oe_alert")
        state = self._new_state(obs, SCOPE_OTHER, STATE_ACTIVE, "trigger")
        state.trigger_at = self.clock.now()
        state.notes.append(
            "other_ensemble_reference: alert is carried in ensemble "
            f"{hex_id(obs.other_eid, 4)}; its text was not received and its end cannot be observed here"
        )
        self._oe[obs.other_eid] = state
        self._touch(state, obs)
        self._publish(state, EVENT_OBSERVED)

    # ================================================================== text

    def note_dls_monitoring(self, sids: set[int]) -> None:
        """Services decoded continuously; for these the label before an alert is known."""
        now = self.clock.monotonic()
        for sid in sids:
            self._dls_monitored_since.setdefault(sid, now)
        for sid in list(self._dls_monitored_since):
            if sid not in sids:
                del self._dls_monitored_since[sid]
                self._dls_hist.pop(sid, None)

    def on_dls(self, sid: int, label: str, language_code: int | None = None) -> None:
        """One reception of the dynamic label of service ``sid``."""
        now = self.clock.monotonic()
        for state in (self._te, self._pre):
            if state is not None and state.dls is not None and state.service_id == sid:
                if state.state == STATE_PRE:
                    continue  # still before the alert: this feeds the baseline below
                if state.dls.language is None and language_code in DAB_LANGUAGES:
                    state.dls.language = DAB_LANGUAGES[language_code]
                if state.dls.add(label, rfc3339_ms(self.clock.now())):
                    if state.text_dirty_mono is None:
                        state.text_dirty_mono = now
                    self.last_text_at = self.clock.now()
        hist = self._dls_hist.setdefault(sid, [])
        if not hist or hist[-1][1] != label:
            hist.append((now, label))
            del hist[:-8]
        self._dls_lang[sid] = language_code

    def on_journaline(self, objects: list[dict]) -> None:
        """Current set of Journaline objects: dicts with object_id, type, title, body."""
        current: dict[int, str] = {}
        for obj in objects:
            try:
                oid = int(obj["object_id"])
            except (KeyError, TypeError, ValueError):
                continue
            title, body = str(obj.get("title") or ""), str(obj.get("body") or "")
            digest = sha256_hex(f"{title}\x1f{body}")
            current[oid] = digest
            for state in [self._te, *self._ended]:
                if state is not None and state.journaline is not None:
                    if state.journaline.add(oid, obj.get("type"), title, body, digest, rfc3339_ms(self.clock.now())):
                        if state.text_dirty_mono is None:
                            state.text_dirty_mono = self.clock.monotonic()
                        self.last_text_at = self.clock.now()
        self._jl_last = current

    def _arm_text(self, state: AlertState) -> None:
        sources = list(self.cfg["text_sources"])
        if state.scope != SCOPE_TUNED:
            return
        if ORIGIN_DLS in sources and state.service_id is not None:
            # The dynamic label and the FIG 0/15 signalling are not switched in the same
            # instant. The baseline therefore is the label that was on air a guard time
            # before the trigger; a label that appeared inside the guard time may already
            # be warning text, so it is kept - and the completeness reported as unknown.
            sid = state.service_id
            edge = self.clock.monotonic() - float(self.cfg["dls_baseline_guard_s"])
            since = self._dls_monitored_since.get(sid)
            known = since is not None and since <= edge
            baseline = None
            recent: list[str] = []
            for changed_at, label in self._dls_hist.get(sid, []):
                if changed_at <= edge:
                    baseline = label
                else:
                    recent.append(label)
            state.dls = DlsCollector(
                sid, known, baseline if known else None, DAB_LANGUAGES.get(self._dls_lang.get(sid) or -1),
                baseline_uncertain=bool(recent) and known,
            )  # fmt: skip
            if known:
                for label in recent:
                    state.dls.add(label, rfc3339_ms(self.clock.now()))
        if ORIGIN_JOURNALINE in sources:
            state.journaline = JournalineCollector(
                dict(self._jl_last) if self._jl_last is not None else None,
                str(self.cfg["journaline_temporal_association"]),
            )

    def _collected_text(self, state: AlertState) -> TextSnapshot:
        snapshots = {}
        if state.dls is not None:
            snapshots[ORIGIN_DLS] = state.dls.snapshot()
        if state.journaline is not None:
            snapshots[ORIGIN_JOURNALINE] = state.journaline.snapshot()
        return choose(snapshots, list(self.cfg["text_sources"]))

    def _flush_text(self, state: AlertState, force: bool) -> bool:
        """Publish a text update when the collected text differs from the published one."""
        if state.dls is None and state.journaline is None:
            return False
        snapshot = self._collected_text(state)
        if not snapshot.text or snapshot.same_content(state.text):
            state.text_dirty_mono = None
            return False
        settled = (
            state.text_dirty_mono is not None
            and self.clock.monotonic() - state.text_dirty_mono >= float(self.cfg["text_settle_s"])
        )
        if not (force or settled or snapshot.status == "complete"):
            return False
        state.text = snapshot
        state.text_dirty_mono = None
        if state.published:
            self._publish(state, EVENT_UPDATED)
        return True

    # ================================================================== timers

    def tick(self) -> None:
        now = self.clock.monotonic()
        te = self._te
        if te is not None:
            self._flush_text(te, force=False)
        for state in list(self._ended):
            self._flush_text(state, force=False)
            if state.text_deadline_mono is not None and now >= state.text_deadline_mono:
                if state.journaline is not None:
                    state.journaline.close()
                self._flush_text(state, force=True)
                self._ended.remove(state)
                self._persist(state)
        pre = self._pre
        if pre is not None and now - pre.last_seen_mono > float(self.cfg["pre_trigger_timeout_s"]):
            self._pre = None
            self._close_silently(pre, STATE_DISCARDED, "pre_trigger_without_trigger")
        for eid, oe in list(self._oe.items()):
            if now - oe.last_seen_mono > float(self.cfg["oe_lapse_s"]):
                del self._oe[eid]
                self._close_silently(oe, STATE_LAPSED, "oe_trigger_signalling_ended")
        for state in self.active_instances():
            if state.dirty and now - state.persisted_mono >= PERSIST_INTERVAL_S:
                self._persist(state)
        last = self._last_end
        if last is not None:
            if last.dirty and now - last.persisted_mono >= 1.0:
                self._persist(last)  # counts of the repeated End form
            if last.ended_mono is not None and now - last.ended_mono > END_REPEAT_WINDOW_S and not last.dirty:
                self._last_end = None

    def flush(self) -> None:
        """Write pending bookkeeping (shutdown)."""
        last = [self._last_end] if self._last_end is not None else []
        for state in [*self.active_instances(), *self._ended, *self._candidates, *last]:
            if state.dirty:
                self._persist(state)

    # ================================================================== internals

    def _new_state(self, obs: Observation, scope: str, state_name: str, phase: str) -> AlertState:
        ens = self.receiver.ensemble()
        now = self.clock.now()
        service_id = service_label = None
        notes: list[str] = []
        flags: list[str] = []
        if scope == SCOPE_TUNED and obs.subchid is not None:
            services = sorted(ens.services_for_subchannel(obs.subchid), key=lambda s: s.sid)
            if services:
                preferred = self.receiver.preferred_service()
                chosen = next((s for s in services if s.sid == preferred), services[0])
                service_id, service_label = chosen.sid, chosen.label
                if len(services) > 1:
                    notes.append(
                        "subchannel_shared_by_services:" + ",".join(sid_hex(s.sid) or "" for s in services)
                    )
            else:
                notes.append(f"no_audio_service_for_subchannel:{obs.subchid}")
            if obs.subchid not in ens.subchannels:
                notes.append(f"subchannel_not_in_mci:{obs.subchid}")
        if self._continuation_of:
            flags.append("association_uncertain")
            notes.append(f"possible_continuation_of:{self._continuation_of}")
            self._continuation_of = None
        state = AlertState(
            alert_id=self.ids.new("alert"),
            scope=scope,
            state=state_name,
            phase=phase,
            eid=ens.eid,
            ecc=ens.ecc,
            ensemble_label=ens.label,
            subchid=obs.subchid,
            other_eid=obs.other_eid,
            stage=obs.stage,
            iid=obs.iid,
            service_id=service_id,
            service_label=service_label,
            area_scope=AREA_UNKNOWN,
            area_complete=False,
            codes=(),
            test_status=signalled_test_status(obs.stage),
            first_seen=now,
            last_seen=now,
            last_seen_mono=self.clock.monotonic(),
            flags=flags,
            notes=notes,
        )
        if obs.kind in ("trigger", "pre_trigger", "oe_trigger"):
            self._apply_area(state, obs)
        self._arm_text(state)
        return state

    def _touch(self, state: AlertState, obs: Observation) -> None:
        state.last_seen = self.clock.now()
        state.last_seen_mono = self.clock.monotonic()
        state.dirty = True
        self._record_frames(state, obs)

    def _record_frames(self, state: AlertState, obs: Observation) -> None:
        now_iso = rfc3339_ms(self.clock.now())
        for raw, decoded in zip(obs.raw_figs, obs.decoded or ({},) * len(obs.raw_figs)):
            entry = state.frames.get(raw)
            if entry is None:
                if len(state.frames) >= 256:
                    continue
                state.frames[raw] = [decoded, now_iso, now_iso, 1, 1]
            else:
                entry[2] = now_iso
                entry[3] += 1
                entry[4] += 1

    def _apply_area(self, state: AlertState, obs: Observation) -> None:
        if obs.location_codes:
            state.area_scope, state.codes, state.area_complete = AREA_CODED, obs.location_codes, obs.area_complete
        else:
            state.area_scope, state.codes, state.area_complete = AREA_ENSEMBLE, (), True
        state.raw_sha256 = sha256_hex(b"".join(obs.raw_figs))
        relevance = self.region.evaluate(state.area_scope, state.codes)
        if relevance == "outside" and not state.area_complete:
            relevance = "unknown"  # the missing part of the alert set may still touch the region
        state.relevance = relevance
        # The nationwide function test addresses one published test spot. Marking it changes
        # nothing about what was signalled (stage, test status) and nothing about the hand-over.
        state.flags = [f for f in state.flags if f != FLAG_FUNCTION_TEST]
        state.notes = [n for n in state.notes if not n.startswith(FUNCTION_TEST_NOTE)]
        if state.area_complete and is_function_test_area(state.codes, self.cfg.get("function_test_codes") or []):
            state.flags.append(FLAG_FUNCTION_TEST)
            state.notes.append(f"{FUNCTION_TEST_NOTE}: area is the published test location of the ASA function test")

    def _update_area(self, state: AlertState, obs: Observation) -> None:
        """A different or completed alert area is a relevant change."""
        new_scope = AREA_CODED if obs.location_codes else AREA_ENSEMBLE
        if not obs.area_complete:
            if state.area_complete or set(obs.location_codes) <= set(state.codes):
                return  # never replace a complete area by a fragment
        elif (new_scope, obs.location_codes) == (state.area_scope, state.codes) and state.area_complete:
            return
        self._apply_area(state, obs)
        state.notes = [n for n in state.notes if not n.startswith("alert_area_changed")]
        state.notes.append("alert_area_changed_or_completed")
        self._publish(state, EVENT_UPDATED)

    def _end(self, state: AlertState, reason: str, observed: bool) -> None:
        """The alert message is over. This never is an all-clear."""
        if state.dls is not None:
            state.dls.close(end_observed=observed)
        if state.published:
            self._flush_text(state, force=True)
        state.state = STATE_ENDED
        state.phase = "end" if observed else "unknown"
        state.ended_at = self.clock.now()
        state.ended_mono = self.clock.monotonic()
        state.end_reason = reason
        if not observed:
            state.flags.append("end_not_observed")
            state.notes.append(f"end_phase_not_observed:{reason}")
        state.notes.append("transmission_ended_is_not_an_all_clear")
        self._fire(self.on_end, state)
        if state.published:
            self._publish(state, EVENT_TRANSMISSION_ENDED)
            if state.journaline is not None:
                state.text_deadline_mono = self.clock.monotonic() + float(self.cfg["text_post_end_s"])
                self._ended.append(state)
        else:
            self._persist(state, event="ended_unpublished")

    def _close_silently(self, state: AlertState, final_state: str, reason: str) -> None:
        """Close without an event to the bot: nothing about the broadcast was proven."""
        if state.dls is not None:
            state.dls.close()
        if state.journaline is not None:
            state.journaline.close()
        state.state = final_state
        state.end_reason = reason
        state.ended_at = self.clock.now()
        self._fire(self.on_end, state)
        self._persist(state, event=f"closed:{reason}")

    # ---------------------------------------------------------------- persistence

    def _test_status(self, state: AlertState, notes: list[str]) -> str:
        base = signalled_test_status(state.stage)
        marker, hint_notes = content_hints(state.text.text)
        notes.extend(hint_notes)
        if marker is None or base == "test":
            return base
        policy = self.cfg["content_hint_policy"]
        if policy == "classify":
            notes.append("test_status_from_content: text calls the message a test")
            return "test"
        if policy == "conflict_unknown" and base == "actual":
            notes.append("test_status_conflict: signalled as actual, text calls the message a test")
            return "unknown"
        return base

    def _instance_row(self, state: AlertState) -> dict[str, Any]:
        src = self.receiver.source
        return {
            "alert_id": state.alert_id,
            "mode": src.mode,
            "gateway_id": src.gateway_id,
            "receiver_id": self.receiver.receiver_id,
            "scope": state.scope,
            "ensemble_id": hex_id(state.eid, 4),
            "ecc": hex_id(state.ecc, 2),
            "other_ensemble_id": hex_id(state.other_eid, 4),
            "subchannel_id": state.subchid,
            "service_id": sid_hex(state.service_id),
            "incident_id": state.iid,
            "stage_raw": state.stage,
            "state": state.state,
            "phase": state.phase,
            "published": int(state.published),
            "test_status": state.test_status,
            "current_revision": state.revision,
            "first_seen_at": rfc3339_ms(state.first_seen),
            "last_seen_at": rfc3339_ms(state.last_seen),
            "trigger_at": rfc3339_ms(state.trigger_at) if state.trigger_at else None,
            "ended_at": rfc3339_ms(state.ended_at) if state.ended_at else None,
            "end_reason": state.end_reason,
            "text_origin": state.text.origin,
            "content_status": state.text.status,
            "area_status": "known" if state.area_scope == AREA_ENSEMBLE or (
                state.area_scope == AREA_CODED and state.area_complete) else (
                "partial" if state.area_scope == AREA_CODED else "unknown"),
            "relevance": state.relevance,
            "flags": store.dumps(sorted(set(state.flags))),
            "runtime": store.dumps(
                {
                    "ensemble_label": state.ensemble_label,
                    "service_label": state.service_label,
                    "area_scope": state.area_scope,
                    "area_complete": state.area_complete,
                    "codes": list(state.codes),
                    "notes": state.notes,
                    "raw_sha256": state.raw_sha256,
                    "text": {
                        "text": state.text.text,
                        "origin": state.text.origin,
                        "status": state.text.status,
                        "language": state.text.language,
                        "headline": state.text.headline,
                        "notes": list(state.text.notes),
                    },
                }
            ),
        }  # fmt: skip

    def _write_frames(self, conn: sqlite3.Connection, state: AlertState) -> None:
        src = self.receiver.source
        for raw, entry in state.frames.items():
            decoded, first_iso, last_iso, _total, pending = entry
            if not pending:
                continue
            store.upsert_frame(
                conn, self.receiver.receiver_id, state.alert_id, "fig0_15", sha256_hex(raw), raw.hex(), decoded,
                first_iso, last_iso, pending, src.decoder_name, src.decoder_version, self.receiver.origin,
            )  # fmt: skip
            entry[4] = 0

    def _persist(self, state: AlertState, event: str | None = None) -> None:
        """Bookkeeping without a revision (last seen, phase, raw frames)."""
        with self.db.write() as conn:
            store.upsert_instance(conn, self._instance_row(state))
            self._write_frames(conn, state)
            if event:
                store.add_decoder_event(
                    conn, self.receiver.receiver_id, rfc3339_ms(self.clock.now()), event,
                    {"phase": state.phase, "state": state.state, "reason": state.end_reason}, state.alert_id,
                )  # fmt: skip
        state.persisted_mono = self.clock.monotonic()
        state.dirty = False

    def _publish(self, state: AlertState, event_type: str) -> None:
        """New immutable revision plus outbox entry, atomically."""
        if state.revision >= MAX_REVISIONS_PER_INSTANCE:
            log.error("alert %s reached the revision limit; further changes are only logged", state.alert_id)
            self._event("revision_limit_reached", {"event_type": event_type}, state.alert_id)
            return
        now = self.clock.now()
        notes = list(state.notes)
        state.test_status = self._test_status(state, notes)
        state.revision += 1
        state.published = True
        event_id = self.ids.new("event")
        facts = AlertFacts(
            alert_id=state.alert_id,
            revision=state.revision,
            phase=state.phase,
            ensemble_id=state.eid,
            ensemble_label=state.ensemble_label,
            ecc=state.ecc,
            service_id=state.service_id,
            service_label=state.service_label,
            subchannel_id=state.subchid,
            incident_id=state.iid,
            stage_raw=state.stage,
            other_ensemble_id=state.other_eid,
            test_status=state.test_status,
            area_scope=state.area_scope,
            area_complete=state.area_complete,
            location_codes=state.codes,
            text=state.text,
            raw_sha256=state.raw_sha256,
            notes=notes,
        )
        envelope = build_envelope(
            self.receiver.source, facts, event_type, event_id, now, self.clock.time_quality(),
            self.receiver.reception(),
        )  # fmt: skip
        payload, digest = serialise(envelope)
        if len(payload.encode("utf-8")) > self.max_request_bytes and envelope["warning"]["area"]["geometry"]:
            # The geometry is derived from the location codes, which stay in the event.
            envelope["warning"]["area"]["geometry"] = None
            envelope["evidence"]["notes"].append("geometry_omitted: request size limit; location codes are complete")
            payload, digest = serialise(envelope)

        outbox_state, outbox_error = store.OUTBOX_PENDING, None
        errors = self.contracts.errors(ENVELOPE, envelope)
        if errors and envelope.get("reception") is not None:
            # Reception figures are diagnostics from a third-party decoder. They must never
            # stand between a warning and the bot: leave them out and say so.
            without = dict(envelope, reception=None)
            without["evidence"] = dict(envelope["evidence"], notes=[
                *envelope["evidence"]["notes"], "reception_omitted: measurement outside the contract range"])
            if not self.contracts.errors(ENVELOPE, without):
                log.warning("alert %s: reception block left out of the event: %s", state.alert_id, errors[:2])
                self._event("reception_omitted", {"errors": [e[:200] for e in errors[:2]]}, state.alert_id)
                envelope, errors = without, []
                payload, digest = serialise(envelope)
        if errors:
            # A bug on our side. Keep the record, do not send something the bot must reject.
            outbox_state, outbox_error = store.OUTBOX_DEAD, "local schema validation failed: " + "; ".join(errors[:3])
            log.error("envelope for alert %s failed validation: %s", state.alert_id, errors[:3])
        elif len(payload.encode("utf-8")) > self.max_request_bytes:
            outbox_state, outbox_error = store.OUTBOX_DEAD, "request exceeds the configured size limit"

        created = rfc3339_ms(now)
        with self.db.write() as conn:
            store.upsert_instance(conn, self._instance_row(state))
            store.insert_revision(
                conn,
                {
                    "alert_id": state.alert_id,
                    "revision": state.revision,
                    "event_id": event_id,
                    "event_type": event_type,
                    "created_at": created,
                    "envelope": payload,
                    "envelope_sha256": digest,
                    "original_text": state.text.text,
                    "original_text_sha256": sha256_hex(state.text.text) if state.text.text else None,
                    "text_origin": state.text.origin,
                    "content_status": state.text.status,
                    "phase": state.phase,
                    "raw": store.dumps(
                        {
                            "alert_set": [entry[0] for entry in state.frames.values()],
                            "text_structure": state.text.structure,
                            "flags": sorted(set(state.flags)),
                            "relevance": {"region": self.region.name, "result": state.relevance},
                        }
                    ),
                },
            )
            store.insert_outbox(
                conn, event_id, state.alert_id, state.revision, event_type, payload, digest, created,
                outbox_state, outbox_error,
            )  # fmt: skip
            self._write_frames(conn, state)
            store.add_decoder_event(
                conn, self.receiver.receiver_id, created, f"revision:{event_type}",
                {"revision": state.revision, "phase": state.phase, "content_status": state.text.status},
                state.alert_id,
            )  # fmt: skip
            if outbox_state == store.OUTBOX_PENDING:
                for hook in self.in_transaction:
                    hook(conn, envelope, state)
        state.persisted_mono = self.clock.monotonic()
        state.dirty = False
        self.last_event_at = now
        log.info(
            "alert %s rev %d %s phase=%s stage=%s iid=%s test=%s text=%s/%s",
            state.alert_id, state.revision, event_type, state.phase, state.stage, state.iid, state.test_status,
            state.text.origin, state.text.status,
        )  # fmt: skip
        for hook in self.on_committed:
            try:
                hook(state, event_type)
            except Exception:  # pragma: no cover - a hook must never undo a commit
                log.exception("post-commit hook failed")

    def _event(self, kind: str, detail: dict, alert_id: str | None = None) -> None:
        with self.db.write() as conn:
            store.add_decoder_event(
                conn, self.receiver.receiver_id, rfc3339_ms(self.clock.now()), kind, detail, alert_id
            )

    def _fire(self, hooks: list[Callable[[AlertState], None]], state: AlertState) -> None:
        for hook in hooks:
            try:
                hook(state)
            except Exception:  # pragma: no cover
                log.exception("lifecycle hook failed")
