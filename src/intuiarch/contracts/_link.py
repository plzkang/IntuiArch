"""Chiplet frame encoding and replay window generation."""
from random import Random

TOP = "link_adapter"
FAMILIES = ("duplex", "bursts", "wrap", "resume")
WORK_UNIT = "bytes"

_BATCHES = 17


def _frame(n, data):
    body = (n & 511) << 10 | data
    # Polynomial long division over the 19-bit header and eight zero bits.
    rem = body << 8
    for i in reversed(range(19)):
        if rem & (256 << i):
            rem ^= 0x107 << i
    return body << 8 | rem


def windows(family: str, seed: int) -> list:
    if family not in FAMILIES:
        raise ValueError(family)
    rng = Random(f"T08/{family}/{seed}")
    batches = []
    for batch in range(_BATCHES):
        loss = set()
        if family == "bursts":
            lo = rng.randrange(16)
            loss = set(range(lo, lo + 10))
        if family == "wrap":
            loss = {0, 1, 30, 31} | set(rng.sample(range(2, 30), 4))
        if family == "resume":
            loss = {2, 3, 6, 7, 19, 31}
        outgoing, incoming = [], []
        for i in range(32):
            n = batch * 32 + i
            outgoing.append(_frame(n, ((n + batch) % 4) << 8 | rng.randrange(256)))
            packet = _frame(n, ((n + 1) % 4) << 8 | rng.randrange(256))
            if i in loss:
                rng.randrange(27)  # Preserve the seeded stream across corrupt frames.
            incoming.append(packet)

        def credits():
            return sum(1 << t for t in range(256) if (batch or t >= 32) and
                       (family == "duplex" or rng.randrange(6)))

        batches.append(dict(tx=outgoing, rx=incoming, grant=credits(), ready=credits(),
                            loss=sum(1 << i for i in loss)))
    return batches
