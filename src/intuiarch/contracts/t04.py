"""T04. Two-level BVH traversal with exact, hierarchy-independent hit tests."""
from fractions import Fraction
from random import Random

from . import t02_04_bus as bus
from .t02_04_bus import activity_window, observe, require

TOP = "ray_query"
FAMILIES = ("primary", "scatter", "deep", "shadow")
WORK_UNIT = "ray queries"
SHAPE = (TOP, 113, 216, 78)
LIMIT = 24000
SPEC = "T04. Multi-ray BVH traversal and robust triangle intersection.\n" + bus.interface(*SHAPE, LIMIT) + """
Process 32 rays r=0..31 in two waves, 16 live slots.
Ray r+16 becomes eligible the cycle AFTER returning r. Start at least one
second-wave ray before all first-wave results. Late returns keep the old ID.
Use one shared scene. cfg_addr=r returns origin at bit 0,
direction at bit 48, unsigned tmax[15:0] at bit 96 and any-hit flag at bit 112.
All vectors are packed x,y,z low to high, signed 16 bits per component.
Trace origin + t*direction for 1 <= t <= tmax (inclusive). Directions need
not be unit length, components may be zero or negative. Treat triangles as
two-sided, edges included, parallel (including coplanar) rays miss.

Fetch one 216-bit record per read. addr=8-bit node address zero extended;
tag[4:0]=r, tag[5] free subtag. Each ray starts at root address 0. Require
a returned parent before fetching its children. Node fields by kind [7:0]:
0 branch: left ptr [15:8], right ptr [23:16]. Left child's axis-aligned
box uses min,max vectors starting at bits 24,72 and right's at bits 120,168.
1 instance: bottom-level root [15:8]. Vector at bit 24 is translation.
Bits [17:16] are quarter turns about Z. To map local to world, rotate
(x,y,z) to (-y,x,z) that many times then add translation. For traversal
subtract translation and apply inverse rotation to both origin and direction.
2 triangle: unique nonzero primitive ID [15:8], vertices at bits 24,72,120.
Trees have no cycles, at most 24 records along a path, a single instance
per path, and no nested transforms. World and local components have magnitude
<=128, direction <=4 per component, tmax <=96. Boxes include their boundaries.

Per ray fetch each visited node once, at most 36 reads. Have outstanding reads
from all 16 first-wave rays simultaneously (root latency 32 edges). Traverse all boxes
intersecting the ray segment, but you may prune if the first possible hit
is at or beyond the current closest hit. Any-hit rays may stop at any hit.
For the nearest-hit probe r=0 avoid even speculative reads of a root child
whose box starts strictly beyond the final hit. Reads already in flight for
a completed ray may drain, with no more reads for it. Return one event per ray
only after all required nodes, including the reported primitive, have returned.

Event bits 4:0 r, bit 5 hit, bits 13:6 primitive ID, bits 45:14 unsigned
numerator, bits 77:46 unsigned denominator. Miss sets everything above r
to zero. A hit requires exact t=numerator/denominator (any equivalent fraction).
Allow any tied closest primitive. Example: z=7 triangle hit from z=0 with
direction (0,0,2) has t=7/2. The families test coherent primary rays, mixed
directions and edge cases, deep stacks, and occlusion with early termination.
"""


def _pack(v):
    return sum((x & 65535) << (16*i) for i, x in enumerate(v))


def _vec(word, bit):
    return tuple(((word >> (bit+i*16) & 65535) ^ 32768)-32768 for i in range(3))


def _add(a, b):
    return tuple(x+y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x-y for x, y in zip(a, b))


def _cross(a, b):
    return tuple(a[i-2]*b[i-1]-a[i-1]*b[i-2] for i in range(3))


def _dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def _turn(v, rotations):
    x, y, z = v
    for _ in range(rotations % 4):
        x, y = -y, x
    return x, y, z


def make_case(family, seed):
    if family not in FAMILIES:
        raise ValueError("unknown T04 family")
    rng = Random(f"ray:geometry:{family}:{seed}")
    timing = Random(f"ray:latency:{family}:{seed}")
    addresses = rng.sample(range(1, 256), 255)
    ids = rng.sample(range(1, 256), 255)
    triangles, rom, mem = {}, {}, {}

    angle = 0

    def triangle(v, translation):
        addr, identity = addresses.pop(), ids.pop()
        triangles[identity] = tuple(_add(_turn(p, angle), translation) for p in v)
        mem[addr] = 2 | identity << 8 | sum(_pack(p) << (24+48*i) for i, p in enumerate(v))
        return addr, tuple(map(min, zip(*v))), tuple(map(max, zip(*v)))

    def branch(left, right, root=False):
        if rng.randrange(2):
            left, right = right, left
        addr = 0 if root else addresses.pop()
        boxes = [*left[1:], *right[1:]]
        mem[addr] = (left[0] << 8 | right[0] << 16 |
                     sum(_pack(v) << (24+48*i) for i, v in enumerate(boxes)))
        return addr, tuple(map(min, zip(left[1], right[1]))), tuple(map(max, zip(left[2], right[2])))

    def instance(offset, extra):
        nonlocal angle
        angle = rng.randrange(1, 4)
        size = rng.randint(7, 10)
        a, b, c, d = ((-size, -size, 0), (size, -size, 0), (size, size, 0), (-size, size, 0))
        tree = branch(triangle((a, b, c), offset), triangle((c, d, a), offset))
        # Thin sloping primitive near the square, plus a chain of side boxes.
        tree = branch(tree, triangle(((4, -5, -2), (5, -5, -1), (4, 6, 1)), offset))
        for i in range(extra):
            x = 25+2*i
            tree = branch(tree, triangle(((x, 0, 2), (x, 2, 3), (x+1, 0, 5)), offset))
        addr = addresses.pop()
        mem[addr] = 1 | tree[0] << 8 | angle << 16 | _pack(offset) << 24
        bounds = [_add(_turn(v, angle), offset) for v in tree[1:]]
        return addr, tuple(map(min, zip(*bounds))), tuple(map(max, zip(*bounds)))

    z = rng.randint(7, 13)
    near = instance((0, 0, z), 19 if family == "deep" else 2)
    far = instance((2, 0, rng.randint(31, 43)), 2)
    sides = [instance((sx, sy, rng.randint(35, 45)), 0)
             for sx in (-32, 32) for sy in (-32, 32)]
    other = branch(branch(sides[0], sides[1]), branch(sides[2], sides[3]))
    branch(near, branch(far, other), root=True)
    for r in range(32):
        origin = rng.randint(-6, 6), rng.randint(-6, 6), 0
        direction = 0, 0, rng.randint(1, 3)
        if family in ("scatter", "shadow"):
            origin = rng.randint(-14, 14), rng.randint(-14, 14), rng.choice((0, 48))
            direction = rng.choice((-1, 0, 1)), 0, (-2 if origin[2] else 2)
        if r == 0:
            origin, direction = (0, 0, 0), (0, 0, 1)
        elif family == "scatter" and r in (1, 2, 3):
            origin, direction = [((0, 0, z), (1, 0, 0)), ((4, 0, 0), (0, 0, 3)),
                                 ((0, 0, z+1), (0, 0, -1))][r-1]
        elif r >= 16 and family == "scatter":
            origin = rng.choice((-32, 32)), rng.choice((-32, 32)), 55
            direction = 0, 0, -rng.randint(1, 3)
        elif r == 1 and family == "shadow":
            origin, direction = (0, 0, 0), (0, 0, 1)
        any_hit = r != 0 and family == "shadow"
        rom[r] = _pack(origin) | _pack(direction) << 48 | 64 << 96 | any_hit << 112
    delay = {a: (32 if not a else timing.randint(2, 13)) for a in mem}
    return dict(family=family, seed=seed, rom=rom, mem=mem, delay=delay, limit=LIMIT,
                triangles=triangles)


def drive(case):
    return bus.drive(case, *SHAPE)


def account_work(events):
    return sum(t.event is not None for t in events)


def _ray(case, r):
    word = case["rom"][r]
    return _vec(word, 0), _vec(word, 48), word >> 96 & 65535, word >> 112


def reference(case, r):
    """Ignore the BVH. Test every transformed triangle using exact half-spaces."""
    o, d, limit, _ = _ray(case, r)
    hits = {}
    for identity, (a, b, c) in case["triangles"].items():
        n = _cross(_sub(b, a), _sub(c, a))
        denom = _dot(n, d)
        if not denom:
            continue
        t = Fraction(_dot(n, _sub(a, o)), denom)
        if not 1 <= t <= limit:
            continue
        x = _add(o, tuple(t*v for v in d))
        if all(_dot(n, _cross(_sub(v, u), _sub(x, u))) >= 0
               for u, v in ((a, b), (b, c), (c, a))):
            hits[identity] = t
    return hits


def _entry(o, d, limit, lo, hi):
    start, end = 1, limit
    for x, v, a, b in zip(o, d, lo, hi):
        if not v:
            if not a <= x <= b:
                return None
        else:
            t, u = Fraction(a-x, v), Fraction(b-x, v)
            start, end = max(start, min(t, u)), min(end, max(t, u))
    return start if start <= end else None


class Traversal:
    def __init__(self, case):
        self.case = case
        self.allowed = [{0} for _ in range(32)]
        self.requested = [set() for _ in range(32)]
        self.returned = [set() for _ in range(32)]
        self.pending, self.completed = set(), set()
        self.width = 0
        self.pruned = 0
        self.reused = False
        self.late = 0

    def arrive(self, c, tag, addr):
        r = tag & 31
        self.pending.remove(tag)
        self.late += r in self.completed
        self.returned[r].add(addr)
        word = self.case["mem"][addr]
        if word & 255 != 2:
            self.allowed[r].add(word >> 8 & 255)
        if word & 255 == 0:
            self.allowed[r].add(word >> 16 & 255)

    def evidence(self, r, addr, o, d, limit, closest):
        require(addr in self.returned[r], f"ray {r} omitted required node {addr}")
        word = self.case["mem"][addr]
        if word & 255 == 1:
            turns = -((word >> 16) & 3)
            self.evidence(r, word >> 8 & 255, _turn(_sub(o, _vec(word, 24)), turns),
                          _turn(d, turns), limit, closest)
        elif word & 255 == 0:
            for i in range(2):
                child = word >> (8+8*i) & 255
                t = _entry(o, d, limit, _vec(word, 24+96*i), _vec(word, 72+96*i))
                if t is not None and (closest is None or t < closest):
                    self.evidence(r, child, o, d, limit, closest)
                elif r == addr == 0 and t is not None and t > closest:
                    require(child not in self.requested[r], "far subtree fetched", "MECHANISM_FAIL")
                    self.pruned += 1

    def step(self, c, read, event):
        if read:
            tag, addr = read
            r = tag & 31
            if r >= 16:
                require(r-16 in self.completed, "slot still active")
                self.reused |= not set(range(16)) <= self.completed
            require(r not in self.completed and addr in self.allowed[r], "late or parentless fetch")
            require(addr not in self.requested[r], "duplicate node fetch")
            self.requested[r].add(addr)
            require(len(self.requested[r]) <= 36, "per-ray traffic cap", "QOS_FAIL")
            self.pending.add(tag)
            self.width = max(self.width, len({t & 31 for t in self.pending if t & 31 < 16}))
        if event is None:
            return
        r, hit, identity = event & 31, event >> 5 & 1, event >> 6 & 255
        require(r not in self.completed, f"duplicate completion {r}")
        hits = reference(self.case, r)
        o, d, limit, any_hit = _ray(self.case, r)
        require(bool(hit) == bool(hits), f"ray {r} hit mismatch")
        closest = min(hits.values(), default=None)
        if hit:
            num, den = event >> 14 & 0xffffffff, event >> 46
            require(den and identity in hits and hits[identity] == Fraction(num, den),
                    f"ray {r} wrong primitive or distance")
            require(any_hit or hits[identity] == closest, f"ray {r} non-nearest hit")
            require(any(self.case["mem"][a] & 65535 == (identity << 8 | 2)
                        for a in self.returned[r]), "missing primitive response")
        else:
            require(event == r, "nonzero miss fields")
        if not (any_hit and hit):
            self.evidence(r, 0, o, d, limit, closest)
        self.completed.add(r)

    def finish(self, c):
        require(len(self.completed) == 32, "missing ray results")
        require(self.width == 16 and self.pruned and self.reused, "missing concurrency or pruning", "MECHANISM_FAIL")
        return dict(concurrent=self.width, pruned=self.pruned, late=self.late,
                    max_reads=max(map(len, self.requested)))


def check(case, events):
    return bus.check_bus(case, events, Traversal(case), account_work)
