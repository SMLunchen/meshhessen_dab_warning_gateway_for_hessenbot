"""FIG 0/15 decoding (ETSI TS 104 089, annex E) and FIB handling."""

from datetime import datetime, timezone

import pytest

from dabgw.fic import encoder as enc
from dabgw.fic.crc import fib_crc_ok, seal_fib
from dabgw.fic.ews import Fig015Error, parse_fig0_15
from dabgw.fic.fib import FicDecoder

# Annex C: the Cardiff alert area, four location codes in 22 bytes.
CARDIFF = [("Z10:B624", 0xCC00), ("Z10:B625", 0xF730), ("Z10:B6283", None), ("Z10:B629", 0x0007)]


def decode(fig: bytes):
    """Decode one encoded FIG 0/15 (header byte, flag byte, body)."""
    flags = fig[1]
    return parse_fig0_15(flags >> 7, (flags >> 6) & 1, (flags >> 5) & 1, fig[2:], fig)


def test_heartbeat_has_empty_field_and_length_one():
    fig = enc.heartbeat(pd=1)
    assert fig[0] & 0x1F == 1  # annex E: identified by a length field of 1
    parsed = decode(fig)
    assert parsed.form == "heartbeat" and parsed.pd == 1 and parsed.cn == 1 and not parsed.anomalies


def test_annex_c_location_codes_byte_exact():
    figs = enc.alert_set(stage=0, iid=3, subchid=17, codes=CARDIFF)
    assert len(figs) == 1
    body = figs[0][2:]
    # Id field: Trigger (01) + SubChId 17; Status: Last=1, Stage=0, IId=3
    assert body[0] == 0b01_010001 and body[1] == 0b1_000_0011
    assert len(body) - 2 == 22  # "The location codes use a total of 22 bytes"
    # LC1: Zone 10, SCF=1, 3 further digits, Digit 1 = B, other digits 624, padding, sub-codes CC00
    assert body[2:8].hex() == "0abb6240cc00"
    assert body[14:18].hex() == "0a4b6283"  # LC3 without sub-codes


def test_annex_c_expands_to_seventeen_rectangles():
    parsed = decode(enc.alert_set(stage=0, iid=3, subchid=17, codes=CARDIFF)[0])
    codes = [c for lc in parsed.location_codes for c in lc.expand()]
    assert len(codes) == 17 and len(set(codes)) == 17
    assert "Z10:B6283" in codes
    assert {"Z10:B624A", "Z10:B624B", "Z10:B624E", "Z10:B624F"} <= set(codes)
    assert {"Z10:B6290", "Z10:B6291", "Z10:B6292"} <= set(codes)
    assert all(len(c.split(":")[1]) == 5 for c in codes)


def test_trigger_fields():
    parsed = decode(enc.alert_set(stage=7, iid=9, subchid=5, codes=[("Z1:92C", None)], last=False, pd=1)[0])
    assert (parsed.form, parsed.subchid, parsed.stage, parsed.iid) == ("trigger", 5, 7, 9)
    assert (parsed.last, parsed.cn, parsed.oe, parsed.pd, parsed.nff) == (0, 0, 0, 1, 0)
    assert parsed.location_codes[0].expand() == ["Z1:92C"]


def test_pre_trigger_carries_seconds_count():
    parsed = decode(enc.alert_set(stage=0, iid=1, subchid=5, pre_trigger_sec=63)[0])
    assert parsed.form == "pre_trigger" and parsed.sec == 63 and parsed.stage == 0


def test_other_ensemble_uses_eid_not_subchannel():
    # A decoder that ignores the OE flag would read 0x10 as "Pre-trigger, SubChId 16".
    parsed = decode(enc.alert_set(stage=4, iid=2, other_eid=0x10BC, codes=[("Z1:9", None)])[0])
    assert parsed.form == "oe_trigger" and parsed.eid == 0x10BC and parsed.subchid is None
    assert parsed.stage == 4 and parsed.iid == 2


def test_sustain_and_end_carry_the_id_field_only():
    assert decode(enc.sustain(5, cn=1)).form == "sustain"
    ended = decode(enc.end(5, cn=0))
    assert ended.form == "end" and ended.subchid == 5 and ended.cn == 0 and ended.stage is None


def test_alert_set_split_into_instances_with_nff():
    codes = [(f"Z1:9{i:X}{j:X}", 0x00FF) for i in range(4) for j in range(4)]  # 16 x 5 bytes
    figs = enc.alert_set(stage=0, iid=1, subchid=5, codes=codes)
    assert len(figs) == 4
    parsed = [decode(f) for f in figs]
    assert [p.nff for p in parsed] == [3, 2, 1, 0]
    assert [p.cn for p in parsed] == [0, 1, 1, 1]
    assert [p.last for p in parsed] == [0, 0, 0, 1]
    assert all(sum(len(lc.raw) for lc in p.location_codes) <= 25 for p in parsed)


@pytest.mark.parametrize(
    "body",
    [
        bytes([0b01_000101]),  # trigger without status field
        bytes([0b01_000101, 0x03, 0x01]),  # truncated location code header
        bytes([0b01_000101, 0x03, 0x01, 0x39, 0x2C]),  # three further digits announced, one byte short
        bytes([0b01_000101, 0x03, 0x3F, 0x09]),  # zone 63
        bytes([0b01_000101, 0x03, 0x01, 0xD9, 0x12, 0x34, 0x50, 0x00, 0x01]),  # SCF=1 with five digits
        bytes([0x10, 0xBC]),  # OE without status
    ],
)
def test_malformed_content_is_rejected(body):
    oe = 1 if body[:2] == bytes([0x10, 0xBC]) else 0
    with pytest.raises(Fig015Error):
        parse_fig0_15(0, oe, 0, body)


def test_fib_crc_and_decoder_counts():
    fib = seal_fib(enc.heartbeat())
    assert fib_crc_ok(fib)
    damaged = bytes([fib[0] ^ 0x01]) + fib[1:]
    assert not fib_crc_ok(damaged)

    decoder = FicDecoder()
    assert decoder.feed(damaged).crc_ok is False
    assert decoder.feed(damaged).ews == ()
    good = decoder.feed(fib)
    assert good.crc_ok and good.ews[0].form == "heartbeat"
    assert (decoder.fib_ok, decoder.fib_crc_failed) == (1, 2)


def test_ensemble_model_from_fic():
    when = datetime(2026, 12, 22, 13, 44, 59, 250000, tzinfo=timezone.utc)
    figs = [
        enc.fig0_0(0x10BC, cif_count=1234),
        enc.fig0_1([(5, 0, 10), (17, 100, 12)]),
        enc.fig0_2_audio(0xD001, 5),
        enc.fig0_2_audio(0xD210, 17),
        enc.fig0_9(0xE0),
        enc.fig0_10(when),
        enc.fig0_13(0xD001, 1, 0x44A),
        enc.fig1_0(0x10BC, "DR Deutschland"),
        enc.fig1_1(0xD001, "ASA DE"),
    ]
    decoder = FicDecoder()
    results = [decoder.feed(fib) for fib in enc.pack_fibs(figs)]
    assert all(r.crc_ok and not r.anomalies for r in results)
    ens = decoder.ensemble
    assert ens.eid == 0x10BC and ens.ecc == 0xE0 and ens.label == "DR Deutschland"
    assert ens.cif_count == 1234
    assert ens.subchannels == {5, 17}
    assert [s.sid for s in ens.services_for_subchannel(5)] == [0xD001]
    assert ens.services[0xD001].label == "ASA DE"
    assert ens.journaline_services() == [0xD001]
    assert ens.time.utc == when and ens.time.has_seconds


def test_rejected_fig015_is_reported_not_interpreted():
    bad = enc.fig0(15, bytes([0b01_000101]))  # trigger without status, valid CRC
    decoder = FicDecoder()
    result = decoder.feed(seal_fib(bad + enc.heartbeat()))
    assert [f.form for f in result.ews] == ["heartbeat"]
    assert decoder.fig015_rejected == 1
    assert any(a.startswith("fig0_15_rejected") for a in result.anomalies)
