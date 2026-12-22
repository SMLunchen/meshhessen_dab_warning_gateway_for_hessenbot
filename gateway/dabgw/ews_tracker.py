"""From single FIG 0/15 instances to confirmed signalling observations.

Responsibilities (ETSI TS 104 089, clauses 6.3 to 6.6 and annex E):

* assemble *alert sets*: one to four FIG 0/15 instances with identical Id and
  Status field describe one alert; the first instance has C/N = 0, NFF counts
  the instances that still follow, the last one has NFF = 0;
* keep tuned ensemble (OE = 0) and other ensemble (OE = 1) signalling apart;
* demand a repetition before anything is reported upwards. A FIB is protected
  by a 16 bit CRC only, so with a bad signal a corrupted block passes roughly
  once in 65 536 times. EWS signalling is repeated at least once per second,
  therefore asking for a second identical observation costs well below a
  second and keeps single corrupted blocks from ever opening an alert.

The tracker has no clock of its own; callers pass monotonic seconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .fic.ews import (
    FORM_END,
    FORM_HEARTBEAT,
    FORM_OE_TRIGGER,
    FORM_PRE_TRIGGER,
    FORM_SUSTAIN,
    FORM_TRIGGER,
    Fig015,
)

SCOPE_TUNED = "te"
SCOPE_OTHER = "oe"

CONFIRM_WINDOW_S = 6.0
"""Two matching observations must fall into this window to confirm each other."""


@dataclass(frozen=True)
class Observation:
    """A confirmed piece of EWS signalling."""

    kind: str  # heartbeat | pre_trigger | trigger | oe_trigger | sustain | end
    at: float
    cn: int = 1
    pd: int = 0
    subchid: int | None = None
    other_eid: int | None = None
    sec: int | None = None
    stage: int | None = None
    iid: int | None = None
    last: int | None = None
    location_codes: tuple[str, ...] = ()
    area_complete: bool = True
    figs_expected: int | None = None
    figs_received: int = 1
    raw_figs: tuple[bytes, ...] = ()
    decoded: tuple[dict, ...] = ()

    @property
    def identity(self) -> tuple:
        """What makes two trigger observations belong to the same alert message."""
        return (self.kind, self.subchid, self.other_eid, self.stage, self.iid)


@dataclass
class _Assembly:
    status: tuple[int, int]  # stage, iid
    expected: int
    figs: list[Fig015]
    started_at: float
    next_nff: int


@dataclass
class _Fragments:
    """FIG instances seen for a key since the last complete set, with repeat counts."""

    status: tuple[int, int]
    first_at: float
    last_at: float
    figs: dict[bytes, list] = field(default_factory=dict)  # raw -> [Fig015, count]
    expected: int | None = None
    reported_codes: tuple[str, ...] | None = None


@dataclass
class TrackerStats:
    heartbeats: int = 0
    alert_sets_complete: int = 0
    alert_sets_broken: int = 0
    unconfirmed_dropped: int = 0
    anomalies: int = 0
    pd_mismatch: int = 0


class EwsTracker:
    def __init__(self, confirmations: int = 2, incomplete_grace_s: float = 4.0) -> None:
        self.confirmations = max(1, int(confirmations))
        self.incomplete_grace_s = incomplete_grace_s
        self.stats = TrackerStats()
        self._assemblies: dict[tuple, _Assembly] = {}
        self._fragments: dict[tuple, _Fragments] = {}
        self._pending: dict[tuple, tuple[float, int]] = {}  # signature -> (first_at, count)
        self._confirmed: dict[tuple, float] = {}
        self.anomalies: list[tuple[float, str]] = []

    def reset(self) -> None:
        self._assemblies.clear()
        self._fragments.clear()
        self._pending.clear()
        self._confirmed.clear()

    # ------------------------------------------------------------------ input

    def feed(self, fig: Fig015, at: float, broadcast_second: int | None = None) -> list[Observation]:
        """Process one FIG 0/15. ``broadcast_second`` is the seconds count of the
        ensemble time, when known, and only serves the P/D plausibility check."""
        for anomaly in fig.anomalies:
            self._anomaly(at, f"{anomaly}:{fig.raw.hex()}")
        if broadcast_second is not None and 0 <= broadcast_second <= 59:
            # P/D is 0 in seconds 0..29 and 1 in seconds 30..59. Allow for the edges:
            # the time reference of a frame and the arrival of FIG 0/10 are not aligned.
            if broadcast_second not in (0, 29, 30, 59) and fig.pd != (1 if broadcast_second >= 30 else 0):
                self.stats.pd_mismatch += 1

        if fig.form == FORM_HEARTBEAT:
            self.stats.heartbeats += 1
            return self._confirm(Observation("heartbeat", at, cn=fig.cn, pd=fig.pd, raw_figs=(fig.raw,)))
        if fig.form in (FORM_SUSTAIN, FORM_END):
            return self._confirm(
                Observation(
                    fig.form, at, cn=fig.cn, pd=fig.pd, subchid=fig.subchid,
                    raw_figs=(fig.raw,), decoded=(fig.to_json(),),
                )  # fmt: skip
            )
        return self._assemble(fig, at)

    def tick(self, at: float) -> list[Observation]:
        """Report alert sets that never completed within the grace period."""
        out: list[Observation] = []
        for key, frag in list(self._fragments.items()):
            if at - frag.last_at > CONFIRM_WINDOW_S * 2:
                del self._fragments[key]
                continue
            if at - frag.first_at < self.incomplete_grace_s:
                continue
            # Only instances that were themselves repeated count towards a partial area.
            figs = [fig for fig, count in frag.figs.values() if count >= self.confirmations]
            if not figs:
                continue
            obs = self._observation(frag.status, figs, at, False, frag.expected)
            if obs.location_codes == frag.reported_codes:
                continue
            frag.reported_codes = obs.location_codes
            out.append(obs)
        for sig, (first_at, _count) in list(self._pending.items()):
            if at - first_at > CONFIRM_WINDOW_S:
                del self._pending[sig]
                self.stats.unconfirmed_dropped += 1
        for sig, seen_at in list(self._confirmed.items()):
            if at - seen_at > CONFIRM_WINDOW_S * 4:
                del self._confirmed[sig]
        for key, asm in list(self._assemblies.items()):
            if at - asm.started_at > CONFIRM_WINDOW_S:
                del self._assemblies[key]
                self.stats.alert_sets_broken += 1
        return out

    # ------------------------------------------------------------------ assembly

    @staticmethod
    def _key(fig: Fig015) -> tuple:
        if fig.form == FORM_OE_TRIGGER:
            return (SCOPE_OTHER, FORM_OE_TRIGGER, fig.eid)
        return (SCOPE_TUNED, fig.form, fig.subchid, fig.sec)

    def _assemble(self, fig: Fig015, at: float) -> list[Observation]:
        key = self._key(fig)
        status = (fig.stage, fig.iid)

        if not fig.location_codes:
            # No location codes: the alert area is the whole ensemble coverage area and
            # the alert set consists of this single instance.
            if fig.cn:
                self._anomaly(at, f"alert_set_without_codes_has_cn_1:{fig.raw.hex()}")
            self._assemblies.pop(key, None)
            self._fragments.pop(key, None)
            self.stats.alert_sets_complete += 1
            return self._confirm(self._observation(status, [fig], at, True, 1))

        frag = self._fragments.get(key)
        if frag is None or frag.status != status:
            frag = self._fragments[key] = _Fragments(status, at, at)
        frag.last_at = at
        entry = frag.figs.setdefault(fig.raw, [fig, 0])
        entry[1] += 1

        nff = fig.nff or 0
        if not fig.cn:
            frag.expected = nff + 1
            if nff == 0:
                return self._complete(key, status, [fig], at)
            self._assemblies[key] = _Assembly(status, nff + 1, [fig], at, nff - 1)
            return []

        asm = self._assemblies.get(key)
        if asm is None or asm.status != status or nff != asm.next_nff:
            # Joined in the middle of a set or lost a FIB. The next repetition will do.
            if asm is not None:
                del self._assemblies[key]
                self.stats.alert_sets_broken += 1
            return []
        asm.figs.append(fig)
        asm.next_nff -= 1
        if nff == 0:
            del self._assemblies[key]
            return self._complete(key, status, asm.figs, at)
        return []

    def _complete(self, key: tuple, status: tuple, figs: list[Fig015], at: float) -> list[Observation]:
        self._fragments.pop(key, None)
        self.stats.alert_sets_complete += 1
        return self._confirm(self._observation(status, figs, at, True, len(figs)))

    def _observation(
        self, status: tuple, figs: list[Fig015], at: float, complete: bool, expected: int | None
    ) -> Observation:
        first = figs[0]
        seen: dict[str, None] = {}
        for f in figs:
            for lc in f.location_codes:
                for code in lc.expand():
                    seen.setdefault(code)
        codes = tuple(seen)
        kind = {FORM_PRE_TRIGGER: "pre_trigger", FORM_TRIGGER: "trigger", FORM_OE_TRIGGER: "oe_trigger"}[first.form]
        return Observation(
            kind,
            at,
            cn=first.cn,
            pd=first.pd,
            subchid=first.subchid,
            other_eid=first.eid,
            sec=first.sec,
            stage=status[0],
            iid=status[1],
            last=figs[-1].last,
            location_codes=codes,
            area_complete=complete,
            figs_expected=expected,
            figs_received=len(figs),
            raw_figs=tuple(f.raw for f in figs),
            decoded=tuple(f.to_json() for f in figs),
        )

    # ------------------------------------------------------------------ confirmation

    def _confirm(self, obs: Observation) -> list[Observation]:
        if self.confirmations <= 1:
            return [obs]
        # The location codes are part of the signature: a corrupted area is not confirmed
        # by a correct repetition. A partial set is confirmed on its own terms.
        signature = (*obs.identity, obs.sec, obs.location_codes, obs.area_complete)
        last_confirmed = self._confirmed.get(signature)
        if last_confirmed is not None and obs.at - last_confirmed <= CONFIRM_WINDOW_S * 4:
            self._confirmed[signature] = obs.at
            return [obs]
        first_at, count = self._pending.get(signature, (obs.at, 0))
        if obs.at - first_at > CONFIRM_WINDOW_S:
            first_at, count = obs.at, 0
        count += 1
        if count >= self.confirmations:
            self._pending.pop(signature, None)
            self._confirmed[signature] = obs.at
            return [obs]
        self._pending[signature] = (first_at, count)
        return []

    def _anomaly(self, at: float, text: str) -> None:
        self.stats.anomalies += 1
        self.anomalies.append((at, text))
        if len(self.anomalies) > 200:
            del self.anomalies[:100]
