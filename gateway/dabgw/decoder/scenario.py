"""Builder for synthetic replay fixtures.

A scenario emits what an EWS ensemble would put into the FIC according to the
insertion rules of ETSI TS 104 089, clause 6.6, thinned out to a few FIBs per
second so that fixtures stay small:

* heartbeat once per second while nothing is signalled,
* pre-trigger alert set once per second,
* trigger alert group repeated continuously (``rate`` times per second),
* sustain once per second,
* end several times per second for two seconds,
* the P/D flag follows the seconds count of the ensemble time (FIG 0/10).

Everything built here is synthetic and is marked as such in the fixture meta
data. It is test data, never evidence of a real broadcast.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..fic import encoder as enc
from ..util import rfc3339


@dataclass
class Alert:
    stage: int
    iid: int
    subchid: int | None = None
    other_eid: int | None = None
    codes: list[tuple[str, int | None]] = field(default_factory=list)

    def figs(self, last: bool, pd: int, pre_trigger_sec: int | None = None) -> list[bytes]:
        return enc.alert_set(
            stage=self.stage, iid=self.iid, subchid=self.subchid, other_eid=self.other_eid,
            codes=self.codes, last=last, pd=pd, pre_trigger_sec=pre_trigger_sec,
        )  # fmt: skip


class Scenario:
    def __init__(
        self,
        name: str,
        description: str,
        start: datetime,
        eid: int = 0x10BC,
        ecc: int = 0xE0,
        ensemble_label: str = "TEST ENSEMBLE",
        services: dict[int, tuple[str, int]] | None = None,
        channel: str = "5C",
        monitored: list[int] | None = None,
        time_quality: str = "synced",
    ) -> None:
        self.name = name
        self.start = start.astimezone(timezone.utc)
        self.eid, self.ecc, self.ensemble_label = eid, ecc, ensemble_label
        self.services = services if services is not None else {0xD001: ("ASA TEST", 5)}
        self.t = 0.0
        self.cif = 0
        self.events: list[dict[str, Any]] = []
        self.meta: dict[str, Any] = {
            "type": "meta",
            "name": name,
            "description": description,
            "synthetic": True,
            "notice": "Synthetic test data built with dabgw.decoder.scenario. Not a recording of a real broadcast.",
            "start_time": rfc3339(self.start),
            "time_quality": time_quality,
            "channel": channel,
            "tail_s": 5.0,
        }
        sids = monitored if monitored is not None else list(self.services)
        if sids:
            self._event(0.0, {"type": "monitor", "sids": [f"{sid:04X}" for sid in sids]})

    # ------------------------------------------------------------------ helpers

    def _event(self, at: float, event: dict[str, Any]) -> None:
        self.events.append({"t": round(at, 3), **event})

    def _fibs(self, at: float, figs: list[bytes]) -> None:
        for fib in enc.pack_fibs(figs):
            self._event(at, {"type": "fib", "hex": fib.hex()})

    def _now(self, at: float) -> datetime:
        return self.start + timedelta(seconds=at)

    def _pd(self, at: float) -> int:
        return 1 if self._now(at).second >= 30 else 0

    def _ensemble_figs(self, at: float) -> list[bytes]:
        self.cif = (self.cif + 250) % 5000
        figs = [enc.fig0_0(self.eid, self.cif), enc.fig0_10(self._now(at)), enc.fig0_9(self.ecc)]
        figs.append(enc.fig0_1([(sub, 54 * i, 10) for i, (_, sub) in enumerate(self.services.values())]))
        for sid, (_, sub) in self.services.items():
            figs.append(enc.fig0_2_audio(sid, sub))
        figs.append(enc.fig1_0(self.eid, self.ensemble_label))
        for sid, (label, _) in self.services.items():
            figs.append(enc.fig1_1(sid, label))
        return figs

    def _second(self, ews_at: list[tuple[float, list[bytes]]]) -> None:
        """One second of FIC: ensemble information plus EWS FIGs at offsets."""
        self._fibs(self.t, self._ensemble_figs(self.t))
        for offset, figs in ews_at:
            self._fibs(self.t + offset, figs)
        self.t += 1.0

    # ------------------------------------------------------------------ phases

    def idle(self, seconds: int = 5) -> "Scenario":
        """No alert: heartbeat once per second."""
        for _ in range(seconds):
            self._second([(0.05, [enc.heartbeat(self._pd(self.t))])])
        return self

    def no_ews(self, seconds: int = 5) -> "Scenario":
        """FIC present, but no FIG 0/15 at all (ensemble does not take part in an EWS)."""
        for _ in range(seconds):
            self._second([])
        return self

    def pre_trigger(self, alert: Alert, seconds: int = 3, sec_field: int = 63, heartbeat: bool = True) -> "Scenario":
        for _ in range(seconds):
            pd = self._pd(self.t)
            ews = [(0.05, [enc.heartbeat(pd)])] if heartbeat else []
            ews.append((0.2, alert.figs(last=True, pd=pd, pre_trigger_sec=sec_field)))
            self._second(ews)
        return self

    def trigger(self, alerts: list[Alert] | Alert, seconds: int = 5, rate: int = 5,
                also: list[bytes] | None = None) -> "Scenario":  # fmt: skip
        """Trigger phase: the alert group is repeated continuously."""
        group = [alerts] if isinstance(alerts, Alert) else list(alerts)
        for _ in range(seconds):
            pd = self._pd(self.t)
            ews: list[tuple[float, list[bytes]]] = []
            for k in range(rate):
                figs: list[bytes] = []
                for index, alert in enumerate(group):
                    figs.extend(alert.figs(last=index == len(group) - 1, pd=pd))
                ews.append((0.05 + k / rate, figs))
            if also:
                ews.append((0.9, list(also)))
            self._second(ews)
        return self

    def sustain(self, subchid: int, seconds: int = 10, oe_alerts: list[Alert] | None = None) -> "Scenario":
        for _ in range(seconds):
            pd = self._pd(self.t)
            figs = [enc.sustain(subchid, cn=0 if oe_alerts else 1, pd=pd)]
            for index, alert in enumerate(oe_alerts or []):
                figs.extend(alert.figs(last=index == len(oe_alerts or []) - 1, pd=pd))
            self._second([(0.05, figs)])
        return self

    def end(self, subchid: int, seconds: int = 2, rate: int = 4) -> "Scenario":
        for _ in range(seconds):
            pd = self._pd(self.t)
            self._second([(0.05 + k / rate, [enc.end(subchid, cn=1, pd=pd)]) for k in range(rate)])
        return self

    def gap(self, seconds: float) -> "Scenario":
        """Reception lost: no FIB at all."""
        self.t += seconds
        return self

    def raw(self, figs: list[bytes], offset: float = 0.5) -> "Scenario":
        """Insert FIGs as they are into the second that was written last."""
        self._fibs(self.t - 1.0 + offset, figs)
        return self

    # ------------------------------------------------------------------ content

    def dls(self, label: str, sid: int | None = None, lang: int | None = 8, at: float | None = None) -> "Scenario":
        sid = sid if sid is not None else next(iter(self.services))
        self._event(self.t if at is None else at, {"type": "dls", "sid": f"{sid:04X}", "label": label, "lang": lang})
        return self

    def journaline(self, objects: list[dict], at: float | None = None) -> "Scenario":
        self._event(self.t if at is None else at, {"type": "journaline", "objects": objects})
        return self

    def rf(self, snr_db: float = 18.5, frequency_offset_hz: float = 12.0, gain_db: float | None = None,
           at: float | None = None) -> "Scenario":  # fmt: skip
        self._event(
            self.t if at is None else at,
            {"type": "rf", "snr_db": snr_db, "frequency_offset_hz": frequency_offset_hz, "gain_db": gain_db,
             "synced": True},
        )  # fmt: skip
        return self

    # ------------------------------------------------------------------ output

    def lines(self) -> list[str]:
        events = sorted(self.events, key=lambda e: e["t"])
        return [json.dumps(self.meta, ensure_ascii=False, sort_keys=True)] + [
            json.dumps(e, ensure_ascii=False, sort_keys=True) for e in events
        ]

    def text(self) -> str:
        return "\n".join(self.lines()) + "\n"

    def write(self, directory: str | Path) -> Path:
        path = Path(directory) / f"{self.name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text(), encoding="utf-8", newline="\n")
        return path
