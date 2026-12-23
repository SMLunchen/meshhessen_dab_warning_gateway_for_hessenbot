"""Live picture of the received signal: spectrum, impulse response, constellation.

welle-cli keeps four snapshots for its own web page and hands them out as raw arrays of
32 bit floats in the byte order of its machine (``webradiointerface.cpp`` of the pinned
commit). Three of them are used here:

``/spectrum``         2048 magnitudes of an FFT over the newest samples, lowest frequency
                      first (the FFT is already shifted). Linear, not in dB.
``/impulseresponse``  2048 values ``10 * log10(|c|)``; ``c`` is the correlation of the
                      received phase reference symbol with the ideal one, one value per
                      sample (0.488 us, 146 m). A circular correlation: the array wraps.
``/nullspectrum``     as ``/spectrum``, but of the null symbol at the start of the last frame.
                      The signal is switched off there except for a few carrier pairs: the
                      identification of the transmitter (TII).
``/constellation``    1200 phases in degrees: the phase step of every 96th carrier against
                      the same carrier of the symbol before, 16 carriers of each of the 75
                      data symbols of the last frame, in the order of transmission.

A snapshot that is not there (no reception, decoder just started) answers 404 or sends
nothing. Everything in this module is diagnostics: it reads, it never feeds the pipeline,
and a wrong or missing snapshot only leaves a part of the picture empty.

Levels are relative. An RTL-SDR is not calibrated and welle-cli reports no absolute level,
so the spectrum is given against the mean level inside the DAB block (= 0 dB) and the
impulse response against its strongest path (= 0 dB).
"""

from __future__ import annotations

import math
import sys
from array import array
from statistics import median
from typing import Any

T_U = 2048  # samples of one OFDM symbol without guard interval, DAB transmission mode I
SAMPLE_RATE_HZ = 2_048_000  # so one FFT bin is one carrier spacing: 1 kHz
CARRIERS = 1536  # occupied carriers: 768 on each side of the unused centre carrier
GUARD_SAMPLES = 504  # guard interval of mode I: 246 us
KM_PER_SAMPLE = 299_792.458 / SAMPLE_RATE_HZ
CONSTELLATION_MAX = 4096  # mode I gives 1200; anything far beyond is not a constellation

SPECTRUM_BINS = 512
# Quiet strips next to the block, used as noise reference: the block ends at 768 kHz from
# the centre and a neighbouring block (1.712 MHz away) begins at 944 kHz.
QUIET_KHZ = (800, 920)
IMPULSE_BEFORE = 192  # samples shown before the strongest path (28 km)
IMPULSE_AFTER = 832  # and after it (122 km; the guard interval covers 74 km)
IMPULSE_STEP = 2
MAX_PATHS = 8
MEDIAN_TO_MEAN = math.log(2)  # median of the power of noise-like bins = ln 2 * their mean

# Waterfall history: one byte per bin, 0 = WATERFALL_MIN_DB, 255 = WATERFALL_MAX_DB.
WATERFALL_MIN_DB = -40.0
WATERFALL_MAX_DB = 10.0

# Transmitter identification (ETSI EN 300 401, 14.8). In mode I the 1536 carriers are four
# segments of 384; each segment has 8 blocks of 24 carrier pairs. A transmitter with main
# identifier p and sub identifier c sends, in the null symbol, pair number c in four of the
# eight blocks - which four is pattern number p, one of the 70 ways to pick 4 out of 8.
TII_BLOCKS = 8
TII_COMBS = 24
TII_SEGMENT_OFFSETS = (-769, -385, 0, 384)  # carrier numbers of pair 0, block 0, per segment
# Pattern p as the tuple of its blocks: the 8 bit values with four ones in ascending order,
# most significant bit = block 0 (0x0F is pattern 0 and means blocks 4 to 7).
TII_PATTERNS = [
    tuple(block for block in range(8) if value >> (7 - block) & 1) for value in range(256) if bin(value).count("1") == 4
]
# The null symbol as welle-cli hands it out starts about 200 samples early and so contains
# the end of the symbol before it, spread over all carriers. An identification therefore
# stands only a few dB above the rest even for the strongest transmitter, and a transmitter
# more than about 8 dB below the strongest one cannot be told from that rest at all.
# What can be done: the identification is sent in every second null symbol only, so the
# pictures with it are compared against the pictures without it, cell by cell. That removes
# everything the two kinds have in common - including the uneven shape of that rest.
TII_PICTURES = 60  # null symbols taken together (a minute while somebody looks, five otherwise)
TII_MIN_PICTURES = 16
TII_LIT_DB = 2.0  # excess that counts as lit with a full set of pictures; more with fewer


def floats(payload: bytes | None, expected: int | None = None) -> list[float] | None:
    """Decode little-endian float32 values; ``None`` if this cannot be such an array."""
    if not payload or len(payload) % 4:
        return None
    values = array("f")
    values.frombytes(payload)
    if sys.byteorder == "big":
        values.byteswap()
    if expected is not None and len(values) != expected:
        return None
    return list(values)


def _db(ratio: float) -> float:
    return 10.0 * math.log10(ratio) if ratio > 1e-12 else -120.0


def spectrum(magnitudes: list[float] | None) -> dict[str, Any] | None:
    """Power spectrum in dB against the mean level inside the block, lowest frequency first."""
    if magnitudes is None or len(magnitudes) != T_U:
        return None
    power = [m * m if math.isfinite(m) else 0.0 for m in magnitudes]
    centre = T_U // 2
    half = CARRIERS // 2
    inside = power[centre - half : centre] + power[centre + 1 : centre + half + 1]
    reference = median(inside) / MEDIAN_TO_MEAN
    if reference <= 0.0:
        return None  # no samples at all: nothing to show, and nothing to relate a level to
    low, high = QUIET_KHZ
    quiet = power[centre - high : centre - low] + power[centre + low : centre + high]
    floor = median(quiet) / MEDIAN_TO_MEAN
    group = T_U // SPECTRUM_BINS
    levels = [round(_db(sum(power[i : i + group]) / group / reference), 1) for i in range(0, T_U, group)]
    return {
        "span_hz": SAMPLE_RATE_HZ,
        "block_hz": CARRIERS * 1000,
        "db": levels,
        # How far the block stands above the noise next to it. Not the SNR of the decoder:
        # read from one FFT, and the tuner's filter already takes a little off the strips.
        "floor_db": round(_db(floor / reference), 1),
        "quiet_khz": list(QUIET_KHZ),
    }


class ImpulseAverage:
    """Running mean of the impulse response, aligned on its strongest path.

    A single frame is noisy: a weak path 23 dB down shows in one picture and not in the
    next, and a list of paths that changes every second is of no use to anyone. Averaged
    over some frames (in power, which is what adds up), such a path is either there or not.
    """

    def __init__(self, weight: float = 0.25) -> None:
        self.weight = weight
        self.power: list[float] | None = None  # relative to the strongest path, offsets -BEFORE .. AFTER
        self.floor: float | None = None

    def add(self, relative_db: list[float], floor_db: float) -> tuple[list[float], float]:
        power = [10.0 ** (level / 10.0) for level in relative_db]
        if self.power is None or len(self.power) != len(power):
            self.power, self.floor = power, floor_db
        else:
            w = self.weight
            self.power = [old + w * (new - old) for old, new in zip(self.power, power)]
            self.floor = self.floor + w * (floor_db - self.floor)  # type: ignore[operator]
        top = max(self.power)
        return [_db(value / top) for value in self.power], self.floor  # type: ignore[return-value]

    def reset(self) -> None:
        self.power = self.floor = None


def impulse(values: list[float] | None, average: ImpulseAverage | None = None) -> dict[str, Any] | None:
    """Impulse response around its strongest path, in dB against that path.

    With ``average`` the result is the running mean over the last pictures, not this one.
    """
    if values is None or len(values) != T_U:
        return None
    # welle-cli sends 10*log10 of an amplitude; twice that is the level of the path.
    levels = [2.0 * v if math.isfinite(v) else -240.0 for v in values]
    peak_index = max(range(T_U), key=levels.__getitem__)
    peak = levels[peak_index]
    if peak <= -200.0:
        return None  # all zero: no frame has been correlated yet
    floor = median(levels) - peak
    window = [levels[(peak_index + offset) % T_U] - peak for offset in range(-IMPULSE_BEFORE - 1, IMPULSE_AFTER + 1)]
    if average is not None:
        window, floor = average.add(window, floor)

    def at(offset: int) -> float:  # offsets -BEFORE-1 .. AFTER: one spare on each side for the comparison of neighbours
        return window[offset + IMPULSE_BEFORE + 1]

    # Paths: local maxima that stand clear of the noise. The correlation of a band-limited
    # signal has side lobes around every path (13 dB down, two samples away), so the
    # neighbourhood of a stronger path does not count as a path of its own.
    threshold = max(floor + 9.0, -24.0)
    candidates = sorted(
        (o for o in range(-IMPULSE_BEFORE, IMPULSE_AFTER) if at(o) >= threshold and at(o) >= at(o - 1) and at(o) > at(o + 1)),
        key=at, reverse=True,
    )  # fmt: skip
    paths: list[int] = []
    for offset in candidates:
        if len(paths) == MAX_PATHS:
            break
        if all(abs(offset - other) > 8 for other in paths):
            paths.append(offset)
    paths.sort()
    shown = [
        round(max(max(at(o + i) for i in range(IMPULSE_STEP)), -99.0), 1)
        for o in range(-IMPULSE_BEFORE, IMPULSE_AFTER, IMPULSE_STEP)
    ]
    return {
        "start_km": round(-IMPULSE_BEFORE * KM_PER_SAMPLE, 2),
        "step_km": round(IMPULSE_STEP * KM_PER_SAMPLE, 4),
        "db": shown,
        "floor_db": round(floor, 1),
        "guard_km": round(GUARD_SAMPLES * KM_PER_SAMPLE, 1),
        "paths": [
            {"delay_km": round(o * KM_PER_SAMPLE, 1), "delay_us": round(o * 1e6 / SAMPLE_RATE_HZ, 1), "db": round(at(o), 1)}
            for o in paths
        ],
    }  # fmt: skip


def constellation(phases: list[float] | None) -> dict[str, Any] | None:
    """Phase steps of the carriers and how far they scatter around the four ideal ones."""
    if not phases or len(phases) > CONSTELLATION_MAX:
        return None
    usable = [p for p in phases if math.isfinite(p) and -180.5 <= p <= 180.5]
    if len(usable) < 16:
        return None
    # pi/4-DQPSK: the ideal steps are 45, 135, -135 and -45 degrees.
    errors = [(p % 90.0) - 45.0 for p in usable]  # distance to the nearest of the four
    return {
        "deg": [round(p) for p in usable],
        "per_symbol": 16,  # 1536 carriers, every 96th: the index divided by 16 is the symbol
        "rms_deg": round(math.sqrt(sum(e * e for e in errors) / len(errors)), 1),
        # What pure noise would give: phases spread evenly, 90 / sqrt(12).
        "noise_rms_deg": 26.0,
    }


def waterfall_row(levels: list[float]) -> bytes:
    """One spectrum as one byte per bin, for the history of the waterfall."""
    span = WATERFALL_MAX_DB - WATERFALL_MIN_DB
    return bytes(max(0, min(255, round((level - WATERFALL_MIN_DB) / span * 255.0))) for level in levels)


def tii_cells(magnitudes: list[float] | None) -> list[list[float]] | None:
    """Energy of every identification cell of one null symbol against the typical cell.

    8 rows (blocks) of 24 values (carrier pairs). Most cells are empty, so their median is
    the noise - whatever a transmitter sends stands far above it.
    """
    if magnitudes is None or len(magnitudes) != T_U:
        return None
    power = [m * m if math.isfinite(m) else 0.0 for m in magnitudes]
    centre = T_U // 2
    cells = [
        [
            sum(power[centre + offset + 1 + 2 * comb + 48 * block + side] for offset in TII_SEGMENT_OFFSETS for side in (0, 1))
            for comb in range(TII_COMBS)
        ]
        for block in range(TII_BLOCKS)
    ]  # fmt: skip
    reference = median(value for row in cells for value in row)
    if reference <= 0.0:
        return None
    return [[value / reference for value in row] for row in cells]


def _mean_cells(pictures: list[list[list[float]]]) -> list[list[float]]:
    return [
        [sum(p[block][comb] for p in pictures) / len(pictures) for comb in range(TII_COMBS)]
        for block in range(TII_BLOCKS)
    ]


def tii(pictures: list[list[list[float]]]) -> dict[str, Any] | None:
    """Which transmitters identify themselves, from many null symbols taken together.

    A sub identifier with exactly four lit blocks names one transmitter. With more than
    four, several transmitters share the sub identifier and their patterns overlap: the
    candidates are listed, the choice needs a list of the transmitters that exist.
    Only the strongest transmitters can be found this way (see above).
    """
    if len(pictures) < TII_MIN_PICTURES:
        return None
    lit_db = TII_LIT_DB * max(1.0, math.sqrt(TII_PICTURES / len(pictures)))
    half = len(pictures) // 2

    def excess(weight: list[tuple[int, int]] | None) -> list[list[float]]:
        """Pictures with identification against pictures without, per cell, in dB."""
        def strength(picture: list[list[float]]) -> float:
            if weight:  # the cells already found: a much sharper test than "any strong cells"
                return sum(picture[block][comb] for block, comb in weight)
            return sum(sorted((value for row in picture for value in row), reverse=True)[:16])

        ranked = sorted(pictures, key=strength, reverse=True)
        carrying, empty = _mean_cells(ranked[:half]), _mean_cells(ranked[half:])
        return [
            [_db(carrying[block][comb] / empty[block][comb]) if empty[block][comb] > 0 else 0.0 for comb in range(TII_COMBS)]
            for block in range(TII_BLOCKS)
        ]

    def read(cells: list[list[float]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        codes: list[dict[str, Any]] = []
        shared: list[dict[str, Any]] = []
        for comb in range(TII_COMBS):
            lit = tuple(block for block in range(TII_BLOCKS) if cells[block][comb] >= lit_db)
            if len(lit) < 4:
                continue  # nothing, or too weak to tell the pattern
            level = round(sum(cells[block][comb] for block in lit) / len(lit), 1)
            if len(lit) == 4:
                codes.append({"main": TII_PATTERNS.index(lit), "sub": comb, "db": level})
            else:
                fitting = [main for main, blocks in enumerate(TII_PATTERNS) if set(blocks) <= set(lit)]
                shared.append({"sub": comb, "blocks": list(lit), "candidates": fitting, "db": level})
        return codes, shared

    cells = excess(None)
    codes, shared = read(cells)
    found = [(block, code["sub"]) for code in codes for block in TII_PATTERNS[code["main"]]]
    found += [(block, entry["sub"]) for entry in shared for block in entry["blocks"]]
    if found:
        # Second look: now that some cells are known, they tell the two kinds of pictures apart.
        cells = excess(found)
        codes, shared = read(cells)
    if not codes and not shared:
        # No difference between the halves. Either nothing is identified, or - against the
        # standard - every null symbol carries it: then it shows against the even floor.
        mean = _mean_cells(pictures)
        floor = median(value for row in mean for value in row)
        plain = [[_db(value / floor) if value > 0 else 0.0 for value in row] for row in mean]
        lit_db_plain = lit_db + 2.0  # the floor itself is uneven by that much
        strong = [[value if value >= lit_db_plain else 0.0 for value in row] for row in plain]
        codes, shared = read([[value + (lit_db - lit_db_plain) if value else 0.0 for value in row] for row in strong])
        if codes or shared:
            cells = plain
    codes.sort(key=lambda code: -code["db"])
    return {
        # Half dB steps: more would be false precision.
        "cells_db": [[round(2 * value) / 2 for value in row] for row in cells],
        "lit_db": round(lit_db, 1),
        "codes": codes,
        "shared": shared,
        "pictures": len(pictures),
        "wanted": TII_PICTURES,
    }
