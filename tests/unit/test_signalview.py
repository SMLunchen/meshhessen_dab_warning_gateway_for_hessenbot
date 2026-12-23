"""Live picture of the signal: what is made of the raw arrays of the decoder.

The formats are those of welle-cli (``webradiointerface.cpp`` of the pinned commit): raw
float32 arrays, the spectrum as linear magnitudes with the lowest frequency first, the
impulse response as ``10*log10`` of the correlation amplitude per sample, the constellation
as phases in degrees.
"""

from __future__ import annotations

import math
import random
import struct

from dabgw import signalview as sv


def block_spectrum(rng: random.Random, above_noise_db: float) -> list[float]:
    """Magnitudes of a DAB block that stands ``above_noise_db`` over noise, noise-like bins."""
    inside = 10 ** (above_noise_db / 10)
    return [
        math.sqrt((inside if 0 < abs(i - 1024) <= 768 else 1.0) * rng.expovariate(1.0))
        for i in range(sv.T_U)
    ]


def test_float_arrays_are_decoded_and_anything_else_is_refused():
    assert sv.floats(struct.pack("<3f", 1.0, 2.0, 3.0)) == [1.0, 2.0, 3.0]
    assert sv.floats(struct.pack("<3f", 1.0, 2.0, 3.0), expected=4) is None
    assert sv.floats(b"") is None and sv.floats(None) is None
    assert sv.floats(b"Could not understand request.\r\n"[:30]) is None  # not a multiple of four bytes


def test_spectrum_is_given_against_the_level_inside_the_block():
    result = sv.spectrum(block_spectrum(random.Random(7), 20.0))
    levels = result["db"]
    assert len(levels) == sv.SPECTRUM_BINS and result["span_hz"] == 2_048_000 and result["block_hz"] == 1_536_000
    inside = levels[80:250] + levels[262:432]  # well inside the block on both sides of the centre
    assert abs(sum(inside) / len(inside)) < 1.0  # the block is the 0 dB reference
    assert abs(result["floor_db"] + 20.0) < 1.5  # and the noise next to it lies 20 dB below
    # Lowest frequency first: the left edge is noise, the first quarter is already block.
    assert sum(levels[:40]) / 40 < -15 and sum(levels[100:140]) / 40 > -3


def test_a_spectrum_without_a_block_shows_no_step():
    result = sv.spectrum(block_spectrum(random.Random(3), 0.0))
    assert abs(result["floor_db"]) < 1.5


def test_spectrum_refuses_what_is_not_one_fft():
    assert sv.spectrum(None) is None
    assert sv.spectrum([1.0] * 100) is None
    assert sv.spectrum([0.0] * sv.T_U) is None  # no samples: no level to relate anything to
    assert sv.spectrum([float("nan")] * sv.T_U) is None


def impulse_response(rng: random.Random, paths: dict[int, float], floor: float = -30.0) -> list[float]:
    """As welle-cli sends it: 10*log10 of the correlation amplitude, noise around ``floor``."""
    values = [floor + rng.gauss(0.0, 1.0) for _ in range(sv.T_U)]
    for index, level in paths.items():
        values[index % sv.T_U] = level
    return values


def test_impulse_response_names_the_paths_by_distance_and_level():
    # Strongest path, an earlier weaker one 50 samples before it, an echo 200 samples after it.
    result = sv.impulse(impulse_response(random.Random(5), {600: 0.0, 550: -4.0, 800: -2.5}))
    paths = result["paths"]
    assert [p["delay_km"] for p in paths] == [-7.3, 0.0, 29.3]  # 146.4 m per sample
    assert [p["db"] for p in paths] == [-8.0, 0.0, -5.0]  # amplitude ratios become level ratios
    assert paths[2]["delay_us"] == 97.7
    assert result["guard_km"] == 73.8 and result["floor_db"] < -50
    # The curve starts 192 samples before the strongest path, two samples per value.
    assert result["start_km"] == -28.11 and len(result["db"]) == 512
    assert result["db"][96] == 0.0 and max(result["db"]) == 0.0


def test_side_lobes_next_to_a_path_are_not_paths():
    result = sv.impulse(impulse_response(random.Random(9), {600: 0.0, 602: -6.5, 598: -6.5, 605: -10.0}))
    assert [p["delay_km"] for p in result["paths"]] == [0.0]


def test_impulse_response_wraps_around_the_end_of_the_array():
    result = sv.impulse(impulse_response(random.Random(2), {2040: 0.0, 2040 + 100: -3.0}))
    assert [p["delay_km"] for p in result["paths"]] == [0.0, 14.6]


def test_impulse_response_without_a_frame_is_refused():
    assert sv.impulse(None) is None and sv.impulse([0.0] * 10) is None
    assert sv.impulse([float("-inf")] * sv.T_U) is None  # log10(0): nothing correlated yet


def test_constellation_scatter_is_measured_against_the_four_ideal_steps():
    rng = random.Random(11)
    clean = sv.constellation([rng.choice([45.0, 135.0, -135.0, -45.0]) for _ in range(1200)])
    assert clean["rms_deg"] == 0.0 and len(clean["deg"]) == 1200 and clean["per_symbol"] == 16
    noisy = sv.constellation([rng.choice([45.0, 135.0, -135.0, -45.0]) + rng.gauss(0.0, 8.0) for _ in range(1200)])
    assert 7.0 < noisy["rms_deg"] < 9.0
    noise = sv.constellation([rng.uniform(-180.0, 180.0) for _ in range(1200)])
    assert abs(noise["rms_deg"] - noise["noise_rms_deg"]) < 1.5  # no signal: as scattered as it gets


def test_constellation_refuses_what_is_not_phases():
    assert sv.constellation(None) is None and sv.constellation([]) is None
    assert sv.constellation([float("nan")] * 1200) is None
    assert sv.constellation([1000.0] * 1200) is None
    assert sv.constellation([45.0] * 100_000) is None


def null_symbol(rng: random.Random, codes: dict[tuple[int, int], float], rest: float = 1.0) -> list[float]:
    """Magnitudes of a null symbol: an even rest, and the carrier pairs of (main, sub) at a level."""
    magnitudes = [math.sqrt(rest * rng.expovariate(1.0)) for _ in range(sv.T_U)]
    for (main, sub), level in codes.items():
        for block in sv.TII_PATTERNS[main]:
            for offset in sv.TII_SEGMENT_OFFSETS:
                for side in (0, 1):
                    index = sv.T_U // 2 + offset + 1 + 2 * sub + 48 * block + side
                    magnitudes[index] = math.sqrt(rest * rng.expovariate(1.0) + level)
    return magnitudes


def pictures(rng: random.Random, codes: dict[tuple[int, int], float], count: int = 60, every: int = 2) -> list:
    """Null symbols as they come: the identification in every second one only."""
    return [sv.tii_cells(null_symbol(rng, codes if n % every == 0 else {})) for n in range(count)]


def test_patterns_are_the_seventy_ways_to_light_four_of_eight_blocks():
    assert len(sv.TII_PATTERNS) == 70 and len(set(sv.TII_PATTERNS)) == 70
    assert sv.TII_PATTERNS[0] == (4, 5, 6, 7) and sv.TII_PATTERNS[69] == (0, 1, 2, 3)  # 0x0F and 0xF0
    assert sv.TII_PATTERNS[12] == (2, 3, 4, 7) and sv.TII_PATTERNS[40] == (0, 3, 5, 7)


def test_transmitters_are_named_by_main_and_sub_identifier():
    rng = random.Random(21)
    # Three transmitters: 7 dB, 3.5 dB and 3 dB above the rest of the null symbol.
    result = sv.tii(pictures(rng, {(12, 3): 4.0, (40, 7): 1.25, (12, 5): 1.0}))
    assert [(code["main"], code["sub"]) for code in result["codes"]] == [(12, 3), (40, 7), (12, 5)]  # strongest first
    assert result["shared"] == [] and result["pictures"] == 60 and result["lit_db"] == 2.0
    assert len(result["cells_db"]) == 8 and len(result["cells_db"][0]) == 24
    assert result["cells_db"][2][3] > 4.0 and abs(result["cells_db"][0][3]) < 1.5  # block 2 of pattern 12 is lit, block 0 is not


def test_two_transmitters_with_one_sub_identifier_cannot_be_told_apart():
    result = sv.tii(pictures(random.Random(5), {(0, 2): 4.0, (69, 2): 4.0, (12, 5): 4.0}))
    assert [(code["main"], code["sub"]) for code in result["codes"]] == [(12, 5)]
    shared = result["shared"][0]
    assert shared["sub"] == 2 and shared["blocks"] == list(range(8)) and len(shared["candidates"]) == 70


def test_too_weak_and_too_few_are_left_alone():
    rng = random.Random(13)
    # 0.5 dB above the rest: not told from it. And noise alone names nobody.
    assert sv.tii(pictures(rng, {(12, 3): 0.12}))["codes"] == []
    quiet = sv.tii(pictures(rng, {}))
    assert quiet["codes"] == [] and quiet["shared"] == []
    assert sv.tii(pictures(rng, {(12, 3): 4.0}, count=10)) is None  # still collecting
    # With fewer pictures the bar is higher, so that nothing is named by chance.
    assert sv.tii(pictures(rng, {(12, 3): 4.0}, count=20))["lit_db"] > 3.0


def test_identification_in_every_null_symbol_is_found_as_well():
    result = sv.tii(pictures(random.Random(34), {(12, 3): 4.0}, every=1))
    assert [(code["main"], code["sub"]) for code in result["codes"]] == [(12, 3)]


def test_null_symbol_and_waterfall_row_refuse_or_clamp():
    assert sv.tii_cells(None) is None and sv.tii_cells([1.0] * 10) is None and sv.tii_cells([0.0] * sv.T_U) is None
    assert sv.tii([]) is None
    assert list(sv.waterfall_row([-45.0, -40.0, -15.0, 10.0, 20.0])) == [0, 0, 128, 255, 255]


def test_averaged_impulse_response_gives_a_steady_list_of_paths():
    """Weak paths come and go from picture to picture; averaged, they are there or not."""
    rng = random.Random(3)
    paths = {700: 0.0, 1033: -6.2, 1117: -6.6, 941: -11.3, 667: -11.4, 956: -11.6}  # amplitudes: two at -12, three at -23 dB

    def picture() -> list[float]:
        values = [-20.0 + 10 * math.log10(max(1e-6, math.sqrt(rng.expovariate(1.0)))) for _ in range(sv.T_U)]
        for index, level in paths.items():
            noise = 10 ** -2.0 * math.sqrt(rng.expovariate(1.0)) * math.cos(rng.uniform(0.0, 6.28))
            values[index] = 10 * math.log10(max(1e-6, abs(10 ** (level / 10) + noise)))
        return values

    average = sv.ImpulseAverage()
    single, averaged = set(), set()
    for count in range(40):
        values = picture()
        single.add(tuple(p["delay_km"] for p in sv.impulse(values)["paths"]))
        result = sv.impulse(values, average)
        if count >= 8:
            averaged.add(tuple(p["delay_km"] for p in result["paths"]))
    assert len(single) > 2  # the reason for averaging
    assert averaged == {(-4.8, 0.0, 35.3, 37.5, 48.7, 61.0)}
    assert result["db"][96] == 0.0 and len(result["db"]) == 512  # still aligned on the strongest path
    average.reset()
    assert average.power is None
