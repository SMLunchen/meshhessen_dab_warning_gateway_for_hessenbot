"""FIB to FIG decoding and the ensemble model derived from the FIC.

Only the FIGs needed by the gateway are interpreted:

====== ==========================================================
0/0    Ensemble identifier, CIF counter
0/1    Sub-channel organisation (which SubChIds exist)
0/2    Service organisation (service -> components -> SubChId)
0/3    Packet mode components (SCId -> SubChId, packet address)
0/9    Extended country code, local time offset
0/10   Date and time (ensemble time, basis of all EWS signalling)
0/13   User applications (Journaline presence per service)
0/15   EWS information
1/0    Ensemble label
1/1    Programme service label
1/5    Data service label
====== ==========================================================

Everything else is skipped by length. A FIB with a failing CRC is counted and
never interpreted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .charset import decode_label
from .crc import END_MARKER, FIB_DATA_LEN, FIB_LEN, fib_crc_ok
from .ews import EXTENSION as EWS_EXTENSION
from .ews import Fig015, Fig015Error, parse_fig0_15

UA_TYPE_JOURNALINE = 0x44A
TMID_STREAM_AUDIO = 0
TMID_STREAM_DATA = 1
TMID_PACKET = 3

_MJD_EPOCH = datetime(1858, 11, 17, tzinfo=timezone.utc)


@dataclass
class ServiceComponent:
    tmid: int
    subchid: int | None = None  # stream mode
    scid: int | None = None  # packet mode
    ascty: int | None = None
    dscty: int | None = None
    primary: bool = False


@dataclass
class Service:
    sid: int
    label: str | None = None
    components: list[ServiceComponent] = field(default_factory=list)
    user_apps: dict[int, set[int]] = field(default_factory=dict)  # SCIdS -> UA types


@dataclass
class PacketComponent:
    scid: int
    subchid: int
    packet_address: int
    dscty: int


@dataclass
class BroadcastTime:
    utc: datetime
    has_seconds: bool
    utc_flag_long_form: bool


@dataclass
class EnsembleInfo:
    """What the FIC told us about the tuned ensemble. ``None`` means not received."""

    eid: int | None = None
    ecc: int | None = None
    label: str | None = None
    cif_count: int | None = None
    lto_half_hours: int | None = None
    subchannels: set[int] = field(default_factory=set)
    services: dict[int, Service] = field(default_factory=dict)
    packet_components: dict[int, PacketComponent] = field(default_factory=dict)
    time: BroadcastTime | None = None

    def services_for_subchannel(self, subchid: int) -> list[Service]:
        """Services with a stream audio component in ``subchid`` (clause 7.6.2)."""
        return [
            s
            for s in self.services.values()
            if any(c.tmid == TMID_STREAM_AUDIO and c.subchid == subchid for c in s.components)
        ]

    def journaline_services(self) -> list[int]:
        return sorted(
            sid
            for sid, s in self.services.items()
            if any(UA_TYPE_JOURNALINE in types for types in s.user_apps.values())
        )

    def to_json(self) -> dict:
        return {
            "eid": None if self.eid is None else f"{self.eid:04X}",
            "ecc": None if self.ecc is None else f"{self.ecc:02X}",
            "label": self.label,
            "cif_count": self.cif_count,
            "subchannels": sorted(self.subchannels),
            "time_utc": None if self.time is None else self.time.utc.isoformat().replace("+00:00", "Z"),
            "services": [
                {
                    "sid": f"{s.sid:04X}" if s.sid <= 0xFFFF else f"{s.sid:08X}",
                    "label": s.label,
                    "components": [
                        {
                            "tmid": c.tmid,
                            "subchid": c.subchid,
                            "scid": c.scid,
                            "ascty": c.ascty,
                            "dscty": c.dscty,
                            "primary": c.primary,
                        }
                        for c in s.components
                    ],
                    "journaline": any(UA_TYPE_JOURNALINE in t for t in s.user_apps.values()),
                }
                for s in sorted(self.services.values(), key=lambda s: s.sid)
            ],
        }


@dataclass(frozen=True)
class FibResult:
    crc_ok: bool
    ews: tuple[Fig015, ...] = ()
    anomalies: tuple[str, ...] = ()
    time_updated: bool = False
    ensemble_changed: bool = False


def split_figs(data: bytes) -> tuple[list[tuple[int, bytes, bytes]], list[str]]:
    """Split the 30 byte FIB data field into (type, payload, raw) triples."""
    figs: list[tuple[int, bytes, bytes]] = []
    anomalies: list[str] = []
    pos = 0
    while pos < FIB_DATA_LEN:
        header = data[pos]
        if header == END_MARKER:
            break
        fig_type, length = header >> 5, header & 0x1F
        if length == 0:
            # Not an end marker and no content: remaining bytes are padding.
            break
        if pos + 1 + length > FIB_DATA_LEN:
            anomalies.append("fig_exceeds_fib")
            break
        figs.append((fig_type, bytes(data[pos + 1 : pos + 1 + length]), bytes(data[pos : pos + 1 + length])))
        pos += 1 + length
    return figs, anomalies


class FicDecoder:
    """Consumes FIBs and keeps the ensemble model up to date."""

    def __init__(self) -> None:
        self.ensemble = EnsembleInfo()
        self.fib_ok = 0
        self.fib_crc_failed = 0
        self.fig015_rejected = 0

    def reset(self) -> None:
        """Forget the ensemble (retune, long reception gap)."""
        self.ensemble = EnsembleInfo()

    def feed(self, fib: bytes) -> FibResult:
        if len(fib) != FIB_LEN or not fib_crc_ok(fib):
            self.fib_crc_failed += 1
            return FibResult(crc_ok=False)
        self.fib_ok += 1

        figs, anomalies = split_figs(fib[:FIB_DATA_LEN])
        ews: list[Fig015] = []
        time_updated = False
        changed = False
        for fig_type, payload, raw in figs:
            try:
                if fig_type == 0:
                    cn, oe, pd, ext = payload[0] >> 7, (payload[0] >> 6) & 1, (payload[0] >> 5) & 1, payload[0] & 0x1F
                    body = payload[1:]
                    if ext == EWS_EXTENSION:
                        try:
                            ews.append(parse_fig0_15(cn, oe, pd, body, raw))
                        except Fig015Error as exc:
                            self.fig015_rejected += 1
                            anomalies.append(f"fig0_15_rejected:{exc}:{raw.hex()}")
                    elif ext == 10 and not oe:
                        time_updated |= self._fig0_10(body)
                    elif oe or cn:
                        # Other ensembles / next configuration: not part of the model.
                        continue
                    elif ext == 0:
                        changed |= self._fig0_0(body)
                    elif ext == 1:
                        changed |= self._fig0_1(body)
                    elif ext == 2:
                        changed |= self._fig0_2(body, pd)
                    elif ext == 3:
                        changed |= self._fig0_3(body)
                    elif ext == 9:
                        changed |= self._fig0_9(body)
                    elif ext == 13:
                        changed |= self._fig0_13(body, pd)
                elif fig_type == 1:
                    changed |= self._fig1(payload)
            except IndexError:
                anomalies.append(f"fig_truncated:{raw.hex()}")
        return FibResult(True, tuple(ews), tuple(anomalies), time_updated, changed)

    # ------------------------------------------------------------------ FIG 0/x

    def _fig0_0(self, b: bytes) -> bool:
        eid = int.from_bytes(b[0:2], "big")
        self.ensemble.cif_count = (b[2] & 0x1F) * 250 + b[3]
        if self.ensemble.eid != eid:
            self.ensemble.eid = eid
            return True
        return False

    def _fig0_1(self, b: bytes) -> bool:
        pos, changed = 0, False
        while pos + 3 <= len(b):
            subchid = b[pos] >> 2
            long_form = b[pos + 2] >> 7
            pos += 4 if long_form else 3
            if subchid not in self.ensemble.subchannels:
                self.ensemble.subchannels.add(subchid)
                changed = True
        return changed

    def _fig0_2(self, b: bytes, pd: int) -> bool:
        pos, changed = 0, False
        sid_len = 4 if pd else 2
        while pos + sid_len + 1 <= len(b):
            sid = int.from_bytes(b[pos : pos + sid_len], "big")
            pos += sid_len
            count = b[pos] & 0x0F
            pos += 1
            components: list[ServiceComponent] = []
            for _ in range(count):
                hi, lo = b[pos], b[pos + 1]
                pos += 2
                tmid = hi >> 6
                primary = bool(lo & 0x02)
                if tmid == TMID_PACKET:
                    components.append(
                        ServiceComponent(tmid, scid=((hi & 0x3F) << 6) | (lo >> 2), primary=primary)
                    )
                else:
                    ty = hi & 0x3F
                    components.append(
                        ServiceComponent(
                            tmid,
                            subchid=lo >> 2,
                            ascty=ty if tmid == TMID_STREAM_AUDIO else None,
                            dscty=ty if tmid == TMID_STREAM_DATA else None,
                            primary=primary,
                        )
                    )
            service = self.ensemble.services.get(sid)
            if service is None:
                service = self.ensemble.services[sid] = Service(sid)
                changed = True
            if service.components != components:
                service.components = components
                changed = True
        return changed

    def _fig0_3(self, b: bytes) -> bool:
        pos, changed = 0, False
        while pos + 5 <= len(b):
            scid = (b[pos] << 4) | (b[pos + 1] >> 4)
            caorg = b[pos + 1] & 0x01
            dscty = b[pos + 2] & 0x3F
            subchid = b[pos + 3] >> 2
            address = ((b[pos + 3] & 0x03) << 8) | b[pos + 4]
            pos += 7 if caorg else 5
            component = PacketComponent(scid, subchid, address, dscty)
            if self.ensemble.packet_components.get(scid) != component:
                self.ensemble.packet_components[scid] = component
                changed = True
        return changed

    def _fig0_9(self, b: bytes) -> bool:
        lto = b[0] & 0x1F
        if b[0] & 0x20:
            lto = -lto
        ecc = b[1]
        changed = self.ensemble.ecc != ecc
        self.ensemble.ecc = ecc
        self.ensemble.lto_half_hours = lto
        return changed

    def _fig0_10(self, b: bytes) -> bool:
        word = int.from_bytes(b[0:4], "big")
        mjd = (word >> 14) & 0x1FFFF
        long_form = bool((word >> 11) & 0x1)
        hours, minutes = (word >> 6) & 0x1F, word & 0x3F
        seconds = millis = 0
        if long_form:
            tail = int.from_bytes(b[4:6], "big")
            seconds, millis = tail >> 10, tail & 0x3FF
        if mjd == 0 or hours > 23 or minutes > 59 or seconds > 60:
            return False
        utc = _MJD_EPOCH + timedelta(days=mjd, hours=hours, minutes=minutes, seconds=seconds, milliseconds=millis)
        self.ensemble.time = BroadcastTime(utc, long_form, long_form)
        return True

    def _fig0_13(self, b: bytes, pd: int) -> bool:
        pos, changed = 0, False
        sid_len = 4 if pd else 2
        while pos + sid_len + 1 <= len(b):
            sid = int.from_bytes(b[pos : pos + sid_len], "big")
            pos += sid_len
            scids, count = b[pos] >> 4, b[pos] & 0x0F
            pos += 1
            types: set[int] = set()
            for _ in range(count):
                ua_type = (b[pos] << 3) | (b[pos + 1] >> 5)
                ua_len = b[pos + 1] & 0x1F
                pos += 2 + ua_len
                types.add(ua_type)
            service = self.ensemble.services.get(sid)
            if service is None:
                service = self.ensemble.services[sid] = Service(sid)
                changed = True
            if service.user_apps.get(scids) != types:
                service.user_apps[scids] = types
                changed = True
        return changed

    # ------------------------------------------------------------------ FIG 1/x

    def _fig1(self, payload: bytes) -> bool:
        charset, oe, ext = payload[0] >> 4, (payload[0] >> 3) & 1, payload[0] & 0x07
        if oe:
            return False
        body = payload[1:]
        if ext == 0:
            ident_len = 2
        elif ext == 1:
            ident_len = 2
        elif ext == 5:
            ident_len = 4
        else:
            return False
        if len(body) < ident_len + 16:
            raise IndexError
        ident = int.from_bytes(body[:ident_len], "big")
        label = decode_label(body[ident_len : ident_len + 16], charset)
        if label is None:
            return False
        if ext == 0:
            if self.ensemble.label != label:
                self.ensemble.label = label
                return True
            return False
        service = self.ensemble.services.get(ident)
        if service is None:
            service = self.ensemble.services[ident] = Service(ident)
        if service.label != label:
            service.label = label
            return True
        return False
