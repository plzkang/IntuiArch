"""Fixed-point uplink detector, stimulus and signal driver."""
from random import Random

from . import _stream

TOP = "mimo_detector"
FAMILIES = ("reuse", "switch", "correlated", "mixed")
WORK_UNIT = "soft bits"
LIMIT = 80000


def _metadata(context, matrix, high, epoch, row, noise, groups):
    return (context << 128 | matrix << 130 | high << 131 | epoch << 132 |
            row << 133 | noise << 138 | groups << 142)


def make_case(family, seed):
    if family not in FAMILIES:
        raise ValueError("unknown T10 family")
    rng = Random(f"mimo:{family}:{seed}")
    groups = {"reuse": 3, "switch": 1}.get(family, 2)
    words, labels = [], []
    for epoch in range(2):
        matrices = []
        noise = [1 if family=="correlated" else rng.randint(2, 15) for _ in range(4)]
        high = [bool((c+epoch) & 1) for c in range(4)]
        for c in range(4):
            mat = []
            for row in range(32):
                vec = [(rng.randint(-7, 7), rng.randint(-7, 7)) for _ in range(8)]
                if family == "correlated" and row < 31:
                    vec[1] = vec[0]
                    vec[3] = (-vec[2][1], vec[2][0])
                mat.append(vec)
            matrices.append(mat)
        for row in range(32):
            for c in range(4):
                payload = sum(((a & 255) | (b & 255) << 8) << (16*j)
                              for j, (a, b) in enumerate(matrices[c][row]))
                words.append(_metadata(c, 1, high[c], epoch, row, noise[c], groups) | payload)
        for group in range(groups):
            symbols = []
            for c in range(4):
                bound = 15 if high[c] else 7
                tx = []
                for j in range(8):
                    pair = [rng.randint(0, bound), rng.randint(0, bound)]
                    if j == 0:
                        pair = [bound, 0]
                    tx.append(tuple(2*m-bound for m in pair))
                    labels.append([m ^ (m >> 1) for m in pair])
                symbols.append(tx)
            for row in range(32):
                for c in range(4):
                    real, imag = rng.randint(-3, 3), rng.randint(-3, 3)
                    for (a, b), (u, v) in zip(matrices[c][row], symbols[c], strict=True):
                        real += a*u - b*v
                        imag += a*v + b*u
                    payload = (real & 65535) | (imag & 65535) << 16
                    words.append(_metadata(c, 0, high[c], epoch, row, noise[c], groups) | payload)
    return dict(family=family, seed=seed, words=words, labels=labels)


def _signed(word, bits):
    sign = 1 << (bits-1)
    return (word & (sign-1)) - (word & sign)


def _round(x, d):
    return (1 if x >= 0 else -1) * ((abs(x) + d//2)//d)


def _dot(xs, ys):
    real = imag = 0
    for (a, b), (c, d) in zip(xs, ys, strict=True):
        real += a*c + b*d
        imag += a*d - b*c
    return real, imag


def _soft(t, bound, noise):
    costs = [((t - 8*(2*m - bound))**2, m ^ (m >> 1)) for m in range(bound+1)]
    for bit in range(bound.bit_length()):
        d0, d1 = (min(d for d, gray in costs if (gray >> bit) & 1 == value) for value in (0, 1))
        yield min(127, max(-127, _round(d1-d0, 4*noise)))


def detect(gram, z, noise, bound):
    def estimate(i, value):
        scale = gram[i][i][0] + noise
        return tuple(max(-8*bound, min(8*bound, _round(v, scale))) for v in value)

    preliminary = [estimate(i, (8*r, 8*q)) for i, (r, q) in enumerate(z)]
    for i, (r, q) in enumerate(z):
        real, imag = 8*r, 8*q
        for j, (a, b) in enumerate(preliminary):
            if i != j:
                u, v = gram[i][j]
                real -= u*a - v*b
                imag -= u*b + v*a
        llrs = [value for t in estimate(i, (real, imag)) for value in _soft(t, bound, noise)]
        yield sum((value & 255) << (8*k) for k, value in enumerate(llrs))


def reference(case):
    """Reconstruct H and Y directly from the packed wire stream."""
    result = []
    words = case["words"]
    for pos in range(0, len(words), 128):
        for c in range(4):
            block = words[pos+c:pos+128:4]
            if (block[0] >> 130) & 1:
                if c == 0:
                    channels = []
                columns = [[(_signed(w >> shift, 8), _signed(w >> (shift+8), 8)) for w in block]
                           for shift in range(0, 128, 16)]
                gram = [[_dot(a, b) for b in columns] for a in columns]
                channels.append((columns, gram))
            else:
                columns, gram = channels[c]
                y = [(_signed(w, 16), _signed(w >> 16, 16)) for w in block]
                z = [_dot(col, y) for col in columns]
                result.extend(detect(gram, z, (block[0] >> 138) & 15,
                                     15 if block[0] & (1 << 131) else 7))
    return result


def drive(case):
    return _stream.drive(TOP, case["words"], 144, len(case["labels"]), 64, LIMIT,
                         case["family"] == "mixed")


def observe(stdout):
    return _stream.observe(stdout, 64, LIMIT)


def account_work(events):
    # Two contexts of each modulation per group, each with eight users.
    return max(0, sum(n for n, _ in events)//128 - 2) * 8 * (2*6 + 2*8)


def activity_window(events):
    return 0, len(events)-_stream.GUARD
