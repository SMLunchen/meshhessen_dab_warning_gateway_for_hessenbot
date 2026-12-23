"""Live picture of the received signal: spectrum, impulse response, constellation.

welle-cli keeps four snapshots for its own web page and hands them out as raw arrays of
32 bit floats in the byte order of its machine (``webradiointerface.cpp`` of the pinned
commit). Three of them are used here:

``/spectrum``         2048 magnitudes of an FFT over the newest samples, lowest frequency
                      first (the FFT is already shifted). Linear, not in dB.
``/impulseresponse``  2048 values ``10 * log10(|c|)``; ``c`` is the correlation of the
                      received phase reference symbol with the ideal one, one value per
                      sample (0.488 us, 146 m). A circular correlation: the array wraps.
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


def impulse(values: list[float] | None) -> dict[str, Any] | None:
    """Impulse response around its strongest path, in dB against that path."""
    if values is None or len(values) != T_U:
        return None
    # welle-cli sends 10*log10 of an amplitude; twice that is the level of the path.
    levels = [2.0 * v if math.isfinite(v) else -240.0 for v in values]
    peak_index = max(range(T_U), key=levels.__getitem__)
    peak = levels[peak_index]
    if peak <= -200.0:
        return None  # all zero: no frame has been correlated yet
    floor = median(levels) - peak

    def at(offset: int) -> float:
        return levels[(peak_index + offset) % T_U] - peak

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
