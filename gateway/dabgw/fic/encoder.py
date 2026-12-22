"""FIG/FIB encoder for synthetic fixtures and tests.

This is the mirror image of the decoder and only produces what the gateway
reads. Data built with it is synthetic test data by definition and must never
be presented as a recording of a real broadcast.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .charset import encode_ebu_latin
from .crc import FIB_DATA_LEN, seal_fib
from .ews import MAX_LOCATION_BYTES_PER_FIG, PHASE_END, PHASE_PRE_TRIGGER, PHASE_SUSTAIN, PHASE_TRIGGER
from .location import parse_code

_MJD_EPOCH = datetime(1858, 11, 17, tzinfo=timezone.utc)


def fig0(ext: int, body: bytes, cn: int = 0, oe: int = 0, pd: int = 0) -> bytes:
    length = 1 + len(body)
    if length > 29:
        raise ValueError("FIG type 0 field too long")
    return bytes([length, (cn << 7) | (oe << 6) | (pd << 5) | ext]) + body


def fig1(ext: int, ident: bytes, label: str) -> bytes:
    body = bytes([ext]) + ident + encode_ebu_latin(label) + b"\xff\x00"  # charset 0, flag field
    return bytes([(1 << 5) | len(body)]) + body


# --------------------------------------------------------------------------- ensemble


def fig0_0(eid: int, cif_count: int = 0) -> bytes:
    return fig0(0, eid.to_bytes(2, "big") + bytes([(cif_count // 250) & 0x1F, cif_count % 250]))


def fig0_1(subchannels: list[tuple[int, int, int]]) -> bytes:
    """(SubChId, start address, table index) in the short form."""
    body = b""
    for subchid, start, index in subchannels:
        body += bytes([(subchid << 2) | (start >> 8), start & 0xFF, index & 0x3F])
    return fig0(1, body)


def fig0_2_audio(sid: int, subchid: int, ascty: int = 63) -> bytes:
    """Programme service with one primary DAB+ audio component."""
    return fig0(2, sid.to_bytes(2, "big") + bytes([0x01, ascty & 0x3F, (subchid << 2) | 0x02]))


def fig0_9(ecc: int, lto_half_hours: int = 2) -> bytes:
    lto = (abs(lto_half_hours) & 0x1F) | (0x20 if lto_half_hours < 0 else 0)
    return fig0(9, bytes([lto, ecc, 0x01]))


def fig0_10(utc: datetime) -> bytes:
    """Long form with seconds, as required for EWS ensembles (TS 104 089, 5.1)."""
    utc = utc.astimezone(timezone.utc)
    mjd = (utc - _MJD_EPOCH).days
    word = (mjd << 14) | (1 << 11) | (utc.hour << 6) | utc.minute
    tail = (utc.second << 10) | (utc.microsecond // 1000)
    return fig0(10, word.to_bytes(4, "big") + tail.to_bytes(2, "big"))


def fig0_13(sid: int, scids: int, ua_type: int) -> bytes:
    return fig0(13, sid.to_bytes(2, "big") + bytes([(scids << 4) | 1, ua_type >> 3, (ua_type & 0x7) << 5]))


def fig1_0(eid: int, label: str) -> bytes:
    return fig1(0, eid.to_bytes(2, "big"), label)


def fig1_1(sid: int, label: str) -> bytes:
    return fig1(1, sid.to_bytes(2, "big"), label)


# --------------------------------------------------------------------------- FIG 0/15


def location_code(code: str, nff: int = 0, subcodes: int | None = None) -> bytes:
    """Encode ``Zn:DIGITS``. With ``subcodes`` the digits are the stem."""
    zone, digits = parse_code(code)
    num = len(digits) - 1
    if subcodes is not None and num > 4:
        raise ValueError("a sub-coded location code has at most five stem digits")
    other = digits[1:] + ("0" if num % 2 else "")
    out = bytes([(nff << 6) | zone, ((1 if subcodes is not None else 0) << 7) | (num << 4) | int(digits[0], 16)])
    out += bytes.fromhex(other)
    if subcodes is not None:
        out += subcodes.to_bytes(2, "big")
    return out


def heartbeat(pd: int = 0) -> bytes:
    return fig0(15, b"", cn=1, oe=0, pd=pd)


def _status(last: int, stage: int, iid: int) -> int:
    return (last << 7) | ((stage & 0x7) << 4) | (iid & 0xF)


def phase_only(phase: int, subchid: int, cn: int = 1, pd: int = 0) -> bytes:
    if phase not in (PHASE_SUSTAIN, PHASE_END):
        raise ValueError("only Sustain and End carry the Id field alone")
    return fig0(15, bytes([(phase << 6) | subchid]), cn=cn, pd=pd)


def sustain(subchid: int, cn: int = 1, pd: int = 0) -> bytes:
    return phase_only(PHASE_SUSTAIN, subchid, cn, pd)


def end(subchid: int, cn: int = 1, pd: int = 0) -> bytes:
    return phase_only(PHASE_END, subchid, cn, pd)


def alert_set(
    *,
    stage: int,
    iid: int,
    subchid: int | None = None,
    other_eid: int | None = None,
    codes: list[tuple[str, int | None]] | None = None,
    last: bool = True,
    pd: int = 0,
    pre_trigger_sec: int | None = None,
) -> list[bytes]:
    """All FIG 0/15 instances of one alert set (1..4).

    ``codes`` is a list of ``(code, subcodes)``; location codes are distributed
    over instances of at most 25 bytes each, NFF counts down to 0 and only the
    first instance has C/N = 0. ``last`` marks the final instance as the last
    one of the alert group.
    """
    if (subchid is None) == (other_eid is None):
        raise ValueError("give either subchid (tuned ensemble) or other_eid")
    if other_eid is not None:
        ident, oe = other_eid.to_bytes(2, "big"), 1
    elif pre_trigger_sec is not None:
        ident, oe = bytes([(PHASE_PRE_TRIGGER << 6) | subchid, pre_trigger_sec & 0x3F]), 0
    else:
        ident, oe = bytes([(PHASE_TRIGGER << 6) | subchid]), 0

    chunks: list[list[tuple[str, int | None]]] = [[]]
    used = 0
    for code, subcodes in codes or []:
        size = len(location_code(code, 0, subcodes))
        if used + size > MAX_LOCATION_BYTES_PER_FIG:
            chunks.append([])
            used = 0
        chunks[-1].append((code, subcodes))
        used += size
    if len(chunks) > 4:
        raise ValueError("an alert set has at most four FIG 0/15 instances")

    figs = []
    for index, chunk in enumerate(chunks):
        nff = len(chunks) - 1 - index
        is_last = last and index == len(chunks) - 1
        body = ident + bytes([_status(int(is_last), stage, iid)])
        body += b"".join(location_code(code, nff, subcodes) for code, subcodes in chunk)
        figs.append(fig0(15, body, cn=0 if index == 0 else 1, oe=oe, pd=pd))
    return figs


# --------------------------------------------------------------------------- FIB


def pack_fibs(figs: list[bytes]) -> list[bytes]:
    """Greedy packing of FIGs into FIBs, order preserved."""
    fibs: list[bytes] = []
    current = b""
    for fig in figs:
        if len(fig) > FIB_DATA_LEN:
            raise ValueError("FIG does not fit into a FIB")
        if len(current) + len(fig) > FIB_DATA_LEN:
            fibs.append(seal_fib(current))
            current = b""
        current += fig
    if current:
        fibs.append(seal_fib(current))
    return fibs
