"""Directed and constrained random inputs for the unmodified Model T01–T04 judges."""
from random import Random

from ..contracts import t01, t02, t03, t04


PROFILES = {
    "T01": {"wide_forward": "overlap", "random_dependencies": "redirect"},
    "T02": {"mul_before_ready": "straggler", "xor_before_ready": "straggler",
            "random_warps": "straggler"},
    "T03": {"small_weight_tail": "mixed", "random_sparse_pages": "continuous"},
    "T04": {"deep_forks": "deep", "random_bvh": "scatter"},
}


def _rv(family, profile, seed, rng):
    case = t01.make_case(family, seed)
    program = case["program"]
    loads, sources, stores = list(range(3, 9)), list(range(3, 11)), list(range(128, 192, 8))
    if profile == "wide_forward":
        # Every SD has a different producer. The forwarded value needs bit 63
        # as well as bit 0, and cannot be reconstructed from a 12-bit ADDI.
        case["words"][1:7] = [0x8000000000000001, (1 << 63)-1, 0xAAAAAAAAAAAAAAAA,
                             0x5555555555555555, 0x00000000FFFFFFFF, 0xFFFFFFFF00000000]
    else:
        rng.shuffle(loads)
        rng.shuffle(sources)
        rng.shuffle(stores)
        # Vary the consumer graph without touching either pending branch.
        for i in range(9):
            program[19+i] = t01._imm(12+i, rng.choice(sources), rng.randrange(-2048, 2048))
    for i, rd in enumerate(loads):
        program[2+i] = t01._imm(rd, 0, 8*(i+1), 3)
    for i, (reg, addr) in enumerate(zip(sources, stores, strict=True)):
        program[10+i] = t01._store(0, reg, addr)
    # The checked forward must come from PC 40, with no intervening alias.
    program[18] = t01._imm(11, 0, stores[0], 3)
    return case


def _simt(family, profile, seed, rng):
    case = t02.make_case(family, seed)
    rom = case["rom"]
    if profile != "random_warps":
        # Matched probes. Keep immediates, DMA, barriers and both blocks intact.
        for w in (5, 6, 7):
            addr = 256*w + 1
            rom[addr] = (rom[addr] & ~15) | (12 if profile == "mul_before_ready" else 1)
        return case

    rewritten = {}
    for w in range(8):
        words = []
        for pc in range(256):
            insn = rom[256*w+pc]
            op = insn & 15
            if op == 7:
                # Only extend full-mask regions. Retain the first two adjacent
                # COPYs and move later prefetches only within their legal slot.
                for _ in range(rng.randrange(3)):
                    words.append(rng.choice((0, 1, 5, 12)) | rng.randrange(256) << 4)
                if w % 4 == 0 and 1 <= insn >> 12 < t02.GENERATIONS-1 and rng.randrange(2):
                    words.append(words.pop(copy_index))
            elif op == 6:
                copy_index = len(words)
            elif op == 9:
                insn = (insn & 0xf00f) | rng.randint(1, 8) << 4
            elif op == 2:
                # Force empty or full branches as well as partial predicates.
                insn = 2 | rng.choice((0, 255, 1 << rng.randrange(8))) << 4
            words.append(insn)
            if op == 10:
                break
        if len(words) > 256:
            raise ValueError("warp ROM overflow")
        rewritten.update({256*w+p: v for p, v in enumerate(words)})
    case["rom"] = rewritten
    return case


def _gqa(family, profile, seed, rng):
    return t03.stress_case(family, profile, seed, rng)


def _rays(family, profile, seed, rng):
    """A root and two instances with 16+1 triangles. Even a full walk fits 35 reads.

    Ray 0 intersects all 15 near sibling boxes but misses those triangles.
    A hit behind them forces every near record, then prunes the far instance.
    """
    randomize = profile == "random_bvh"
    mem, triangles, rom = {}, {}, {}
    addresses = rng.sample(range(1, 256), 34)
    identities = rng.sample(range(1, 256), 17)
    x, y = (rng.randint(-6, 6), rng.randint(-6, 6)) if randomize else (0, 0)
    near_z = rng.randint(6, 14) if randomize else 8
    depths = sorted(rng.sample(range(30), 16)) if randomize else list(range(16))

    def branch(left, right, root=False):
        if rng.randrange(2):
            left, right = right, left
        addr = 0 if root else addresses.pop()
        boxes = [*left[1:], *right[1:]]
        mem[addr] = left[0] << 8 | right[0] << 16 | sum(
            t04._pack(v) << (24+48*i) for i, v in enumerate(boxes))
        return addr, tuple(map(min, zip(left[1], right[1]))), tuple(map(max, zip(left[2], right[2])))

    def tree(leaves):
        if len(leaves) == 1:
            return leaves[0]
        split = rng.randrange(1, len(leaves)) if randomize else len(leaves)-1
        return branch(tree(leaves[:split]), tree(leaves[split:]))

    def instance(offset, levels):
        angle = rng.randrange(4) if randomize else 1
        leaves = []
        for z in levels:
            # The miss triangles stop at x+y=-4. Their AABBs include (0,0).
            if z == levels[-1]:
                vertices = ((-8, -8, z), (8, -8, z), (0, 8, z))
            else:
                tilt = rng.randint(0, 1) if randomize else 0
                vertices = ((-8, -8, z), (4, -8, z+tilt), (-8, 4, z))
            addr, ident = addresses.pop(), identities.pop()
            triangles[ident] = tuple(t04._add(t04._turn(v, angle), offset) for v in vertices)
            mem[addr] = 2 | ident << 8 | sum(
                t04._pack(v) << (24+48*i) for i, v in enumerate(vertices))
            leaves.append((addr, tuple(map(min, zip(*vertices))), tuple(map(max, zip(*vertices)))))
        if randomize:
            rng.shuffle(leaves)
        else:
            # Nest the hit beside the closest miss. Near-first traversal then
            # defers the other 14 intersected siblings on the way down.
            leaves.insert(0, leaves.pop())
        local = tree(leaves)
        addr = addresses.pop()
        mem[addr] = 1 | local[0] << 8 | angle << 16 | t04._pack(offset) << 24
        corners = [t04._add(t04._turn(v, angle), offset) for v in local[1:]]
        return addr, tuple(map(min, zip(*corners))), tuple(map(max, zip(*corners)))

    branch(instance((x, y, near_z), depths), instance((x, y, 60), [0]), root=True)
    hit_z = near_z + depths[-1]
    probes = [
        ((x, y, 0), (0, 0, 1), 64),            # root pruning
        ((x, y, 0), (0, 0, 1), hit_z),         # exact far clip
        ((x, y, 0), (0, 0, 1), hit_z-1),       # one step short
        ((x, y, hit_z+1), (0, 0, -1), 64),     # exact near clip
        ((x, y, 0), (0, 0, 4), 64),            # non-unit direction
    ]
    for r in range(32):
        if r < len(probes):
            o, d, limit = probes[r]
        else:
            o = (x+rng.randint(-9, 9), y+rng.randint(-9, 9), rng.choice((0, 64)))
            d = (rng.randint(-1, 1), rng.randint(-1, 1), rng.randint(1, 4)*(-1 if o[2] else 1))
            limit = rng.randint(1, 96)
        any_hit = r >= 16 and bool(rng.randrange(2))
        rom[r] = t04._pack(o) | t04._pack(d) << 48 | limit << 96 | any_hit << 112
    delay = {a: (32 if not a else rng.randint(2, 13)) for a in mem}
    return dict(family=family, seed=seed, rom=rom, mem=mem, delay=delay, limit=t04.LIMIT,
                triangles=triangles)


def make_case(task, profile, seed):
    if profile not in PROFILES.get(task, {}):
        raise ValueError("unknown stress task or profile")
    family = PROFILES[task][profile]
    build = {"T01": _rv, "T02": _simt, "T03": _gqa, "T04": _rays}[task]
    key = seed if profile.startswith("random_") else 0
    case = build(family, profile, key, Random(f"stress:{task}:{profile}:{key}"))
    case["seed"] = seed
    return case
