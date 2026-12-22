"""FIB CRC (ETSI EN 300 401, clause 5.2.1).

CRC-16 with generator x^16 + x^12 + x^5 + 1, register preset to all ones,
result transmitted inverted.
"""

from __future__ import annotations

FIB_LEN = 32
FIB_DATA_LEN = 30
END_MARKER = 0xFF


def _build_table() -> tuple[int, ...]:
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
        table.append(crc)
    return tuple(table)


_TABLE = _build_table()


def crc16(data: bytes) -> int:
    """CRC word as it is transmitted (already inverted)."""
    crc = 0xFFFF
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ _TABLE[(crc >> 8) ^ b]
    return crc ^ 0xFFFF


def fib_crc_ok(fib: bytes) -> bool:
    if len(fib) != FIB_LEN:
        return False
    return crc16(fib[:FIB_DATA_LEN]) == int.from_bytes(fib[FIB_DATA_LEN:], "big")


def seal_fib(figs: bytes) -> bytes:
    """Complete a FIB: FIG data, end marker, zero padding, CRC word."""
    if len(figs) > FIB_DATA_LEN:
        raise ValueError(f"FIB data field too long: {len(figs)} > {FIB_DATA_LEN}")
    data = figs
    if len(data) < FIB_DATA_LEN:
        data = data + bytes([END_MARKER]) + bytes(FIB_DATA_LEN - len(data) - 1)
    return data + crc16(data).to_bytes(2, "big")
