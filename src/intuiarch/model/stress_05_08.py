"""Protocol stress inputs for T05–T08, separate from the scored generators.

Named corners keep the triggering structure fixed while retaining seeded data.
Each random profile uses its own deterministic stream. The original family
selects the peer and all checks, including the reboot and isolation checks.
"""
from random import Random

from ..contracts import plugin, t06, t08


PROFILES = {
    "T05": {"tenant_burst": "stream", "random_tenants": "mixed"},
    "T06": {"split_spares": "pressure", "random_layout": "reboot"},
    "T07": {"bias_churn": "migration", "blocked_heads": "isolation",
            "dual_boundary": "migration", "random_arbitration": "migration"},
    "T08": {"paired_bit": "duplex", "random_replay": "resume"},
}


def _hbm(case, profile, rng):
    for trace in case["runs"]:
        requests = trace["requests"]
        if profile == "tenant_burst":
            # Preserve 16 requests per tenant and every non-tenant input.
            # ID 12 is eligible behind 12 requests from tenant 0, before
            # the first fence. Serving the first 12 in order violates QoS.
            donors = iter(r for r in requests[12:] if r["tenant"] == 0)
            for r in requests[:12]:
                if r["tenant"]:
                    other = next(donors)
                    r["tenant"], other["tenant"] = 0, r["tenant"]
        else:
            # Exercise both sides of the 12-transfer boundary. The mixed
            # family also carries same-address dependences and both directions.
            hot = rng.randrange(4)
            length = rng.randint(8, 16)
            tail = [t for t in range(4) for _ in range(16 - (length if t == hot else 0))]
            rng.shuffle(tail)
            tenants = [hot]*length + tail
            fences = {rng.randint(length+2, 29), rng.randint(32, 58)}
            for r in requests:
                r["tenant"] = tenants[r["id"]]
                r["fence"] = int(r["id"] in fences)


def _flash(case, profile, rng):
    image = case["image"]
    for die in range(4):
        start = 2048*die
        if profile == "split_spares":
            # Break the circular free span. A linear append after block 63
            # reaches an occupied block even though another spare exists.
            a, b = start+10*32, start+62*32
            image[a:a+32], image[b:b+32] = image[b:b+32], image[a:a+32]
            continue

        words = image[start:start+2048]
        live = [w for w in words if t06.nand._version(w) == 2]
        stale = [w for w in words if t06.nand._version(w) == 1]
        rng.shuffle(live)
        rng.shuffle(stale)
        # Two nonadjacent holes, including across the circular boundary.
        first = rng.randrange(64)
        holes = {first, (first+rng.randint(2, 62)) % 64}
        # Redistribute exactly 256 live pages. A paired offset preserves
        # the sum and leaves 2..7 live pages per full block for viable GC.
        counts = [5]*8 + [4]*54
        for i in range(0, 62, 2):
            shift = rng.randint(-2, 2)
            counts[i] += shift
            counts[i+1] -= shift
        rng.shuffle(counts)
        for block in range(64):
            dst = start+block*32
            if block in holes:
                contents = [0]*32
            else:
                n = counts.pop()
                contents = [live.pop() for _ in range(n)] + [stale.pop() for _ in range(32-n)]
                rng.shuffle(contents)
            image[dst:dst+32] = contents


def _switch(case, profile, rng):
    from ..contracts import t07
    return t07.stress_case(case, profile, rng)


def _link(case, profile, rng):
    if profile == "paired_bit":
        # A same-number pair of payload flips preserves parity but breaks
        # CRC-8. The original good frame immediately follows the bad copy.
        case["wire"].insert(0, case["rx"][0] ^ (3 << 8))
        return

    # Select independent traffic classes. Regenerate CRC after changing
    # the stream field in either direction.
    for key in ("tx", "rx"):
        case[key] = [t08.codec._frame(n, rng.randrange(4) << 8 | ((w >> 8) & 255))
                     for n, w in enumerate(case[key])]
    loss = [0]*t08.N
    n = rng.randrange(1, 20)
    while n < t08.N:
        end = min(t08.N, n+rng.randint(1, 10))
        loss[n:end] = [1]*(end-n)
        n = end+rng.randint(16, 40)
    case["loss"] = loss
    case["stale"] = bool(rng.randrange(2))

    # RX errors are independent from the TX loss mask. Probe both sides
    # of each sequence wrap with duplicate, wrong epoch and bad CRC.
    wire = []
    for n, frame in enumerate(case["rx"]):
        if n in (255, 256, 511, 512) or rng.randrange(7) == 0:
            if n:
                wire.append(case["rx"][n-1])
            wire.append(t08.codec._frame(n ^ 256, frame >> 8 & 1023))
            a, b = rng.sample(range(8, 18), 2)
            wire.append(frame ^ (1 << a) ^ (1 << b))
        wire.append(frame)
    case["wire"] = wire

    # Keep both ends granted at each epoch boundary. Independent outages
    # can reach the full six active edges even if interrupted by a pause.
    ctrl = [0]*32
    while len(ctrl) < t08.LIMIT:
        epoch = [3]*48
        for bit in (1, 2):
            width = 6 if len(ctrl) == 32 else rng.randint(1, 6)
            offset = rng.randint(1, 47-width)
            for c in range(offset, offset+width):
                epoch[c] &= ~bit
        if len(ctrl) == 32 or rng.randrange(2):
            pos = rng.randint(1, 47)
            epoch[pos:pos] = [4]*rng.randint(1, 12)
        ctrl.extend(epoch)
    case["controls"] = ctrl[:t08.LIMIT]


def make_case(task, profile, seed):
    if task not in PROFILES or profile not in PROFILES[task]:
        raise ValueError(f"unknown stress profile {task}/{profile}")
    case = plugin(task).make_case(PROFILES[task][profile], seed)
    rng = Random(f"Full/stress/{task}/{profile}/{seed}")
    {"T05": _hbm, "T06": _flash, "T07": _switch, "T08": _link}[task](case, profile, rng)
    return case
