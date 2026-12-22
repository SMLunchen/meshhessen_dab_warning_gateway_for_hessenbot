"""FIG 0/15 - EWS information (ETSI TS 104 089 V1.1.1, annex E).

Layout of the type 0 field for extension 15::

    Id field      OE=0:  Phase(2) SubChId(6) [Rfa(2) Sec(6) when Phase = Pre-trigger]
                  OE=1:  EId(16)
    Status field  Last(1) Stage(3) IId(4)        only Pre-trigger / Trigger / OE
    Location code NFF(2) Zone(6) | SCF(1) NumDigits(3) Digit1(4)
                  | OtherDigits(4 x NumDigits) | Padding(4 if NumDigits odd)
                  | SubCodes(16 if SCF)          zero or more, to the end of the FIG

The heartbeat form has an empty type 0 field. The three flags of the FIG type
0 header have EWS specific meaning: C/N carries the SIV (0 = first FIG of an
alert set / alert group not empty, 1 = continuation / nothing to evaluate),
OE selects tuned or other ensemble and P/D is the sleep synchronisation flag
(0 in seconds 0..29, 1 in seconds 30..59). An always-on monitor like this
gateway evaluates both P/D values; the flag is kept for plausibility checks.

This module only decodes single FIG instances. Assembling alert sets and
following the phases is the job of :mod:`dabgw.ews_tracker`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .location import LocationCodeError, format_code

EXTENSION = 15

PHASE_PRE_TRIGGER = 0
PHASE_TRIGGER = 1
PHASE_SUSTAIN = 2
PHASE_END = 3

STAGE_TEST = 7
STAGE_NAMES = {
    0: "level1_start",
    1: "level1_update",
    2: "level1_repeat",
    3: "level1_critical",
    4: "level2_start",
    5: "level2_update",
    6: "level2_repeat",
    7: "test",
}

FORM_HEARTBEAT = "heartbeat"
FORM_PRE_TRIGGER = "pre_trigger"
FORM_TRIGGER = "trigger"
FORM_SUSTAIN = "sustain"
FORM_END = "end"
FORM_OE_TRIGGER = "oe_trigger"

_PHASE_FORMS = {
    PHASE_PRE_TRIGGER: FORM_PRE_TRIGGER,
    PHASE_TRIGGER: FORM_TRIGGER,
    PHASE_SUSTAIN: FORM_SUSTAIN,
    PHASE_END: FORM_END,
}

MAX_LOCATION_BYTES_PER_FIG = 25


class Fig015Error(ValueError):
    """The FIG passed the FIB CRC but its content violates annex E."""


@dataclass(frozen=True)
class LocationCode:
    zone: int
    digits: str  # stem digits as transmitted (Digit 1 + Other digits), upper case hex
    nff: int
    subcodes: int | None  # 16 flag bits, b0 = sub-area 0; None when SCF = 0
    raw: bytes

    def expand(self) -> list[str]:
        """Individual spherical rectangles in ``Zn:XXXX`` notation."""
        if self.subcodes is None:
            return [format_code(self.zone, self.digits)]
        return [
            format_code(self.zone, f"{self.digits}{i:X}")
            for i in range(16)
            if self.subcodes & (1 << i)
        ]

    def to_json(self) -> dict:
        return {
            "zone": self.zone,
            "digits": self.digits,
            "nff": self.nff,
            "subcodes": None if self.subcodes is None else f"{self.subcodes:04X}",
            "raw": self.raw.hex(),
            "codes": self.expand(),
        }


@dataclass(frozen=True)
class Fig015:
    cn: int
    oe: int
    pd: int
    form: str
    subchid: int | None = None
    sec: int | None = None
    eid: int | None = None
    last: int | None = None
    stage: int | None = None
    iid: int | None = None
    location_codes: tuple[LocationCode, ...] = ()
    anomalies: tuple[str, ...] = ()
    raw: bytes = field(default=b"", compare=False)

    @property
    def has_status(self) -> bool:
        return self.form in (FORM_PRE_TRIGGER, FORM_TRIGGER, FORM_OE_TRIGGER)

    @property
    def nff(self) -> int | None:
        return self.location_codes[0].nff if self.location_codes else None

    def to_json(self) -> dict:
        return {
            "fig": "0/15",
            "form": self.form,
            "cn": self.cn,
            "oe": self.oe,
            "pd": self.pd,
            "subchid": self.subchid,
            "sec": self.sec,
            "eid": None if self.eid is None else f"{self.eid:04X}",
            "last": self.last,
            "stage": self.stage,
            "stage_name": None if self.stage is None else STAGE_NAMES[self.stage],
            "iid": self.iid,
            "location_codes": [lc.to_json() for lc in self.location_codes],
            "anomalies": list(self.anomalies),
            "raw": self.raw.hex(),
        }


def parse_fig0_15(cn: int, oe: int, pd: int, body: bytes, raw: bytes = b"") -> Fig015:
    """Decode the type 0 field (the bytes after the C/N-OE-P/D-Extension byte)."""
    anomalies: list[str] = []

    if not body:
        if oe:
            anomalies.append("heartbeat_with_oe_flag")
        if not cn:
            anomalies.append("heartbeat_with_cn_0")
        return Fig015(cn, oe, pd, FORM_HEARTBEAT, anomalies=tuple(anomalies), raw=raw)

    pos = 0
    subchid = sec = eid = None
    if oe:
        if len(body) < 3:
            raise Fig015Error("OE form needs EId and Status field")
        eid = int.from_bytes(body[0:2], "big")
        pos = 2
        form = FORM_OE_TRIGGER
    else:
        phase, subchid = body[0] >> 6, body[0] & 0x3F
        pos = 1
        form = _PHASE_FORMS[phase]
        if phase == PHASE_PRE_TRIGGER:
            if len(body) < 3:
                raise Fig015Error("Pre-trigger form needs Sec and Status field")
            if body[1] >> 6:
                anomalies.append("rfa_not_zero")
            sec = body[1] & 0x3F
            if sec > 59 and sec != 63:
                anomalies.append("sec_out_of_range")
            pos = 2
        elif phase == PHASE_TRIGGER:
            if len(body) < 2:
                raise Fig015Error("Trigger form needs the Status field")
        else:
            if len(body) > 1:
                anomalies.append("trailing_bytes_after_id_field")
            return Fig015(cn, oe, pd, form, subchid=subchid, anomalies=tuple(anomalies), raw=raw)

    status = body[pos]
    pos += 1
    last, stage, iid = status >> 7, (status >> 4) & 0x7, status & 0xF

    codes: list[LocationCode] = []
    location_bytes = len(body) - pos
    if location_bytes > MAX_LOCATION_BYTES_PER_FIG:
        anomalies.append("location_codes_exceed_25_bytes")
    while pos < len(body):
        start = pos
        if len(body) - pos < 2:
            raise Fig015Error("truncated location code header")
        nff, zone = body[pos] >> 6, body[pos] & 0x3F
        scf, num_digits, digit1 = body[pos + 1] >> 7, (body[pos + 1] >> 4) & 0x7, body[pos + 1] & 0xF
        pos += 2
        if zone > 41:
            raise Fig015Error(f"zone {zone} does not exist")
        if num_digits > 5 or (scf and num_digits > 4):
            raise Fig015Error(f"Num digits {num_digits} not allowed with SCF={scf}")
        other_len = (num_digits + 1) // 2
        sub_len = 2 if scf else 0
        if len(body) - pos < other_len + sub_len:
            raise Fig015Error("truncated location code")
        other = body[pos : pos + other_len].hex().upper()
        pos += other_len
        if num_digits % 2 and other[-1] != "0":
            anomalies.append("location_padding_not_zero")
        digits = f"{digit1:X}{other[:num_digits]}"
        subcodes = None
        if scf:
            subcodes = int.from_bytes(body[pos : pos + 2], "big")
            pos += 2
            if bin(subcodes).count("1") in (0, 1, 16):
                # Legal to decode, but the encoder should have used a plain code.
                anomalies.append("subcodes_inefficient_or_empty")
        try:
            code = LocationCode(zone, digits, nff, subcodes, bytes(body[start:pos]))
            code.expand()
        except LocationCodeError as exc:
            raise Fig015Error(str(exc)) from exc
        if scf and subcodes == 0:
            raise Fig015Error("sub-codes field without any sub-area")
        codes.append(code)

    if codes and len({c.nff for c in codes}) > 1:
        anomalies.append("nff_differs_within_fig")

    return Fig015(
        cn,
        oe,
        pd,
        form,
        subchid=subchid,
        sec=sec,
        eid=eid,
        last=last,
        stage=stage,
        iid=iid,
        location_codes=tuple(codes),
        anomalies=tuple(anomalies),
        raw=raw,
    )
