"""NAND page encoding and deterministic flash workloads."""
from random import Random

TOP = "ftl_ctrl"
FAMILIES = ("hot_cold", "overwrite", "pressure", "reboot")
WORK_UNIT = "logical bytes"

_READ, _WRITE, _TRIM, _FLUSH = range(4)


def _page(lpn, gen, hint, data, trim=False):
    return (1 << 63 | trim << 62 | hint << 60 | lpn << 50 | gen << 32 | data)


def make_case(family: str, seed: int) -> dict:
    if family not in FAMILIES:
        raise ValueError(family)
    rng = Random(f"ftl/{family}/{seed}")
    image = []
    for die in range(4):
        for block in range(62):
            live = [4*block+i for i in range(4)]
            if block < 8:
                live.append(248+block)
            words = [_page(die*256+i, 2, die, rng.getrandbits(32)) for i in live]
            words += [_page(die*256+rng.randrange(256), 1, die, 0) for _ in range(32-len(live))]
            rng.shuffle(words)
            image.extend(words)
        image.extend([0]*64)
    requests = []

    def issue(op, lpn=0, hint=0):
        value = rng.getrandbits(32) if op == _WRITE else 0
        requests.append((op, lpn, hint, len(requests)+3, value))

    # Probe the initial state, then force read-after-write and read-after-trim.
    issue(_READ, rng.randrange(1024))
    for i in range(768 if family == "pressure" else 256):
        if family == "hot_cold":
            lpn = rng.randrange(1024 if i % 6 == 0 else 16)
            hint = 3 if lpn >= 16 else lpn % 3
        else:
            lpn = rng.randrange(128 if family == "overwrite" else 1024)
            hint = i % 4 if family != "pressure" else (0 if i % 3 else rng.randrange(4))
        issue(_TRIM if i % (4 if family == "overwrite" else 19) == 0 else _WRITE, lpn, hint)
        if i % 4 == 0:
            issue(_READ, lpn)
        if i % 31 == 17:
            issue(_FLUSH)
            issue(_READ, rng.randrange(1024))
    issue(_FLUSH)
    return dict(family=family, seed=seed, image=image, requests=requests)


def _lpn(word):
    return word >> 50 & 1023


def _version(word):
    return word >> 32 & 0x3ffff
