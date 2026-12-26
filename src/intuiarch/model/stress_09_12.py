"""Additional public input distributions. All four tasks use their existing wire peers."""
from random import Random

from ..contracts import t09, t10, t12

PROFILES = {
    "T09": {"stripe_extreme": "stripes", "random_stripe_edges": "backpressure"},
    "T10": {"rounding_ties": "switch", "random_correlation": "correlated"},
    "T11": {"cutoff_ties": "dense", "random_aperture": "calibration"},
    "T12": t12.STRESS,
}


def _video(family, rng):
    # The public peer expands a 32-bit initial state, width and texture class.
    # Only move the initial state. All following pixels obey the peer's recurrence.
    if rng is None:
        # First Y plane uses mode 1. The first 64 rows have CDEF bypass.
        # The first high pixel of the second stripe must therefore emerge as 1023.
        width, index, noise, low = 64, 56*64, 27, 0
    else:
        width = rng.choice((24, 32, 64))
        planes = list(t09._planes({"width":width}))
        i = rng.randrange(len(planes))
        frame, plane, w, _ = planes[i]
        sub = int(plane != 0)
        y = (rng.choice((56,120)) >> sub) + rng.choice((-2,-1,0,1))
        x = rng.choice((0, 1, w//2, w-2, w-1))
        index = sum(a*b for _,_,a,b in planes[:i]) + y*w+x
        # Force 0 in frame 0 or 1023 in frame 1 at the selected stripe boundary.
        noise = rng.choice(range(323*frame, 1024, 324))
        low = rng.getrandbits(22)
    state = noise << 22 | low
    inverse = pow(1664525, -1, 1 << 32)
    for _ in range(index+1):
        state = ((state-1013904223)*inverse) & 0xffffffff
    return dict(width=width, kind=t09.FAMILIES.index(family), state=state)


def _channel(epoch, context, rng):
    if rng is None:
        # Swap the silent and unit channels at the epoch boundary. Unit H with
        # N=15 produces the exact Q3 estimates +/-8/16 before rounding.
        silent = (context in (0,3)) != bool(epoch)
        rows = [[(int(not silent and r==j),0) for j in range(8)] for r in range(32)]
        return rows, 4 if silent else 15

    rows = [[(rng.randint(-7,7),rng.randint(-7,7)) for _ in range(8)] for _ in range(32)]
    a,b,c,d = rng.sample(range(8),4)
    for src,dst in ((a,b),(c,d)):
        turn = rng.randrange(4)
        exceptions = rng.sample(range(32),rng.randint(1,4))
        for r,row in enumerate(rows):
            x,y = row[src]
            for _ in range(turn):
                x,y = -y,x
            if r in exceptions:
                x += 1 if x < 7 else -1
            row[dst] = x,y
    return rows, rng.choice((1,2,8,15))


def _mimo(rng):
    words, labels = [], []
    groups = 1 if rng is None else 2
    for epoch in (0,1):
        channels = [_channel(epoch,c,rng) for c in range(4)]
        for block in range(groups+1):
            symbols = []
            if block:
                for c in range(4):
                    bound = 15 if (c+epoch)%2 else 7
                    symbols.append([])
                    for j in range(8):
                        if rng is None:
                            # Alternating (+1,-1), (-1,+1) constellation coordinates.
                            a = (bound+1)//2 - (j%2)
                            b = bound-a
                        else:
                            a,b = rng.randint(0,bound), rng.randint(0,bound)
                        labels.append([a^(a>>1), b^(b>>1)])
                        symbols[c].append((2*a-bound,2*b-bound))
            for r in range(32):
                for c,(matrix,noise) in enumerate(channels):
                    row = matrix[r]
                    if not block:
                        payload = sum(((a&255) | (b&255)<<8) << (16*j)
                                      for j,(a,b) in enumerate(row))
                    else:
                        x,y = (0,0) if rng is None else (rng.randint(-3,3),rng.randint(-3,3))
                        for (a,b),(u,v) in zip(row,symbols[c],strict=True):
                            x += a*u-b*v
                            y += a*v+b*u
                        payload = (x & 65535) | (y & 65535)<<16
                    words.append(t10.detector._metadata(c,int(not block),(c+epoch)%2,
                                                        epoch,r,noise,groups) | payload)
    return dict(words=words,labels=labels)


def _radar(rng):
    frames = []
    for epoch in (0,1):
        cube = [0]*4096
        if rng is None:
            phase = 0 if not epoch else 0xE4E4E4E4
            # A single live antenna makes all sixteen beam powers equal.
            # 64 equal peaks, one stronger late peak, and a local tie at 31 vs 0.
            for r in range(0,128,4):
                for d in (0,16):
                    cube[32*r+d] = (64+epoch) << (16*(15*epoch))
            cube[31] = cube[0]
            cube[4095] = 128 << (16*(15*epoch))  # -128 on the real axis
        else:
            phase = rng.getrandbits(32)
            if epoch and phase == frames[0]["phase"]:
                phase ^= 1
            # Isolated centers guarantee exactly the requested CFAR population.
            # Randomize both position and per-antenna complex amplitude/phase.
            start = rng.randrange(32)
            grid = [32*r+(start+3*k)%32 for r in range(rng.randrange(3),128,3)
                    for k in range(10)]
            for index in rng.sample(grid,rng.choice((63,64,65,96))):
                raw = bytearray(rng.randbytes(32))
                raw[0],raw[1] = rng.randint(1,63),rng.randint(64,127)
                cube[index] = int.from_bytes(raw,"little")
        frames.append(dict(phase=phase,cube=cube))
    return dict(frames=frames)


def make_case(task, profile, seed):
    """Build a case in the original plugin's input format. Corners ignore the seed."""
    if task not in PROFILES or profile not in PROFILES[task]:
        raise ValueError(f"unknown stress profile {task}/{profile}")
    family = PROFILES[task][profile]
    randomize = profile.startswith("random_")
    key = f"stress/{task}/{profile}/{seed}"
    rng = Random(key) if randomize else None
    if task == "T09":
        fields = _video(family,rng)
    elif task == "T10":
        fields = _mimo(rng)
    elif task == "T11":
        fields = _radar(rng)
    else:
        return t12.stress_case(profile, seed)
    return dict(family=family,seed=seed if randomize else 0,**fields)
