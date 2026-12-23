#!/usr/bin/env python3
"""A DAB signal for the bench: no SDR, no antenna, and still the real decoder.

Writes a DAB mode I transmission (null symbol with transmitter identification, phase
reference symbol, 75 data symbols with random pi/4-DQPSK data) from five transmitters at
different distances, with noise, as unsigned 8 bit IQ at
2.048 MS/s - the format of an RTL-SDR recording. welle-cli plays such a file in a loop and
synchronises on it, so the live picture of the signal in the interface (spectrum, impulse
response, constellation) can be checked against something whose paths and noise are known:

    python tools/dab_test_signal.py <welle.io>/src/backend/phasetable.cpp out/dabtest.u8.iq [snr_db]

    docker run -d --name test-decoder --network dab-warning-gateway-dev_default \
        -v "$PWD/out:/iq:ro" --entrypoint /opt/welle/bin/welle-cli meshhessen/dab-decoder:0.1.0 \
        -f /iq/dabtest.u8.iq -w 7979
    # and a gateway with DABGW_DECODER_BACKEND=welle DABGW_DECODER_URL=http://test-decoder:7979

Expected in the interface: paths at -5.9, 0, +8.8, +30.7 and +55.6 km with about -6, 0, -5,
-10 and -16 dB; a block that stands about 19 dB above the noise next to it for the default
18 dB; a carrier 980 kHz above the centre; four phase clusters. Every path is a transmitter
of its own with an identification (TII): 12/05, 12/03, 40/07, 21/09 and 30/03 in the order of
the paths. The second and the last share sub identifier 3, so their two patterns overlap and
only 12/05, 40/07 and 21/09 can be named from the signal alone.

What it is not: the FIC carries random bits and never decodes ("kein gueltiger FIC"), and
there is no audio. It tests the signal picture, not the reception of warnings.

The phase reference table is read from the decoder's own source at run time and not copied
here. Needs numpy (not a dependency of the gateway). The file name must end in ".u8.iq".
"""
import re
import sys

import numpy as np

source, out = sys.argv[1], sys.argv[2]
snr_db = float(sys.argv[3]) if len(sys.argv) > 3 else 18.0
code = open(source, encoding="utf-8").read()
mode1 = code[code.index("modeI_table"):code.index("modeII_table")]
rows = [r for r in (tuple(map(int, m)) for m in re.findall(r"^\s*\{\s*(-?\d+),\s*(-?\d+),\s*(\d+),\s*(\d+)\}", mode1, re.M)) if r[0] != -1000]
h = [list(map(int, re.search(rf"h{i}\[\] = \{{([^}}]+)\}}", code).group(1).replace("\n", " ").split(","))) for i in range(4)]
assert len(rows) == 48 and all(len(x) == 32 for x in h), (len(rows), [len(x) for x in h])

TU, TG, TNULL, K, L = 2048, 504, 2656, 1536, 76
carriers = [k for k in range(-K // 2, K // 2 + 1) if k != 0]

def phi(k):
    for kmin, kmax, i, n in rows:
        if kmin <= k <= kmax:
            return np.pi / 2 * (h[i][k - kmin] + n)
    raise ValueError(k)

rng = np.random.default_rng(20261223)
prs = np.exp(1j * np.array([phi(k) for k in carriers]))
bins = np.array([k % TU for k in carriers])

def symbol(z):
    spectrum = np.zeros(TU, dtype=complex)
    spectrum[bins] = z
    x = np.fft.ifft(spectrum) * np.sqrt(TU)
    return np.concatenate([x[-TG:], x])

# The network: five transmitters. (delay in samples, amplitude, phase, TII main, TII sub).
# The strongest is not the first to arrive, and two of them share a sub identifier.
transmitters = [
    (0, 0.50, 0.3, 12, 5),
    (40, 1.00, 0.0, 12, 3),
    (100, 0.60, 2.1, 40, 7),
    (250, 0.35, -1.2, 21, 9),
    (420, 0.20, 0.7, 30, 3),
]
PATTERNS = [[b for b in range(8) if v >> (7 - b) & 1] for v in range(256) if bin(v).count("1") == 4]


def null_symbol(main, sub):
    """Null symbol with the identification of one transmitter (EN 300 401, 14.8): carrier
    pair number `sub` in the four blocks of pattern `main`, in all four segments, each pair
    with the phase the phase reference symbol has on its first carrier."""
    spectrum = np.zeros(TU, dtype=complex)
    for block in PATTERNS[main]:
        for offset in (-769, -385, 0, 384):
            k = offset + 1 + 2 * sub + 48 * block
            spectrum[k % TU] = spectrum[(k + 1) % TU] = np.exp(1j * phi(k))
    x = np.fft.ifft(spectrum) * np.sqrt(TU)
    return np.concatenate([x[-(TNULL - TU):], x])


frames = 100  # 9.6 s: enough different frames for averages over many null symbols to mean something
body = []  # what all transmitters send alike: per frame the phase reference and the data symbols
for _ in range(frames):
    z = prs
    symbols = [symbol(z)]
    for _ in range(L - 1):
        z = z * np.exp(1j * (np.pi / 4 + np.pi / 2 * rng.integers(0, 4, K)))
        symbols.append(symbol(z))
    body.append(np.concatenate(symbols))
# Not a whole number of the player's 32768 byte blocks: at an exact end welle-cli's file
# input pads a block of zero bytes, which then sits in its spectrum buffer as pure DC.
tail = np.zeros(1000, dtype=complex)
length = frames * (TNULL + len(body[0])) + len(tail)

received = np.zeros(length, dtype=complex)
for delay, gain, phase, main, sub in transmitters:
    # The identification is sent in every second null symbol; the others are empty.
    own = [np.concatenate([null_symbol(main, sub) if n % 2 == 0 else np.zeros(TNULL, dtype=complex), body[n]]) for n in range(frames)]
    signal = np.concatenate(own + [tail])
    received += gain * np.exp(1j * phase) * np.roll(signal, delay)  # the file is played in a loop
paths = [(d, g, ph) for d, g, ph, _, _ in transmitters]
signal = received  # only its length is used below
power = np.mean(np.abs(received[TNULL:TNULL + 20 * (TU + TG)]) ** 2)
# A weak carrier 980 kHz above the centre, outside the block: shows which side is up.
received += 0.05 * np.sqrt(power) * np.exp(2j * np.pi * 980e3 / 2.048e6 * np.arange(len(signal)))
# Start in the middle of a frame: after every loop the player refills its spectrum buffer
# from the start of the file, and that should not be the (empty) null symbol.
received = np.roll(received, -(TNULL + 10 * (TU + TG)))
sigma = np.sqrt(power / 10 ** (snr_db / 10) / 2)
received += sigma * (rng.standard_normal(len(signal)) + 1j * rng.standard_normal(len(signal)))

scale = 127.5 / (4.5 * np.sqrt(np.mean(np.abs(received) ** 2) / 2))
iq = np.empty(2 * len(received), dtype=np.float64)
iq[0::2], iq[1::2] = received.real, received.imag
np.clip(np.round(127.5 + scale * iq), 0, 255).astype(np.uint8).tofile(out)
print(f"{out}: {len(received)} samples = {len(received) / 2.048e6:.2f} s, SNR {snr_db} dB, transmitters "
      + ", ".join(f"{m:02d}/{c:02d} at {(d - 40) * 0.14638:+.1f} km {20 * np.log10(g):+.1f} dB" for d, g, _, m, c in transmitters))
