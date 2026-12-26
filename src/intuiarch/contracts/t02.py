"""Two blocks of programmable warps competing for a tagged DMA and shared banks."""
from random import Random

from . import t02_04_bus as bus
from .t02_04_bus import activity_window, observe, require

TOP = "simt"
FAMILIES = ("tiles", "diverge", "banks", "straggler")
WORK_UNIT = "thread blocks"
SHAPE = (TOP, 16, 64, 83)
LIMIT = 8192
GENERATIONS = 12
SPEC = "T02. Programmable SIMT cluster.\n" + bus.interface(*SHAPE, LIMIT) + """
Eight resident warps w=0..7 of eight lanes, partitioned into independent
blocks b=w>>2. Each warp starts at PC p=0, mask=255, one unsigned byte R[i]
per lane initially 0. ROM at 256*w+p: op[3:0], imm[11:4], g[15:12].
Report execution events one per edge in program order within a warp:
event_data={R7,...,R0,mask[7:0],p[7:0],w[2:0]} using the entire post-state.
Advance p after each instruction, except partial LD. Empty masks still report.
Run each warp at least once before any READY. Interleave warps freely.
All eight lanes of both blocks' four warps must finish all 12 generations.

0 ADD imm. 1 XOR imm. 5 SHFL copies old R[i XOR (imm & 7)] to R[i].
12 MUL by imm. These update active lanes only, modulo 256.
2 IF pushes the current mask then retains only lanes with R[i]&imm nonzero.
3 ELSE complements within the saved parent mask. 4 JOIN pops that mask.
Maximum nesting two. Example: mask=3, R0=2, R1=1 and IF 1 gives mask=2.
6 COPY: only local warp 0 (w%4==0). Issue a read in the SAME event with
addr=imm, tag=2*b+g%2. No other reads. At response the eight bytes become
available in block b's slot g%2 (byte 0 low). Do not overwrite a slot until
all four consumers released g-2. Prefetch the next slot during consumption.
7 READY: can execute only after response for g. 8 RELEASE: consumption done.
Both are block barriers. Each warp that reports one waits until all four
reported the same (op,g). No same-edge use of response data.
9 LD XORs shared byte j=(i*imm+(w%4))%8 into each lane i. Banks j%4 each
allow one access per edge, even for repeated j. Report nonempty disjoint
lane subsets as mask with the same p until all lanes served once.
11 STORE writes the complete result vector at unique word 8*g+w through
the event itself. 10 END terminates the warp. COPY, barriers, LD, STORE
and END occur under full participation. Exactly 24 total reads, 96 stores.
Overlap arithmetic with outstanding copies. In the straggler family issue
COPY of g=0 and g=1 before the first returns for at least one block, such
that g=1 returns first (latencies 32 and 2). Cases vary contiguous layouts,
nested data-dependent divergence, bank hotspots, and late consumers.
"""


def lanes(value):
    return [i for i in range(8) if value & (1 << i)]


def make_case(family, seed):
    if family not in FAMILIES:
        raise ValueError(family)
    rng = Random(f"simt:program:{family}:{seed}")
    data = Random(f"simt:memory:{family}:{seed}")
    timing = Random(f"simt:latency:{family}:{seed}")
    rom, mem, delay = {}, {}, {}
    for b in range(2):
        addresses = rng.sample(range(128*b, 128*b+128), GENERATIONS)
        for g, a in enumerate(addresses):
            mem[a] = data.getrandbits(64)
            delay[a] = (2 if g%2 else 32) if family == "straggler" else timing.randint(9, 25)
        for local in range(4):
            w = b*4+local
            words = []

            def emit(op, imm=0, g=0):
                words.append(op | imm << 4 | g << 12)

            emit(0, rng.randrange(256))
            if not local:
                emit(6, addresses[0])
            for g in range(GENERATIONS):
                if not local and g+1 < GENERATIONS:
                    emit(6, addresses[g+1], g+1)
                emit(rng.choice([0, 1, 12]), rng.randrange(1, 256))
                emit(7, g=g)
                emit(9, rng.choice([2, 4, 8]) if family == "banks" else 1, g)
                if family == "diverge" or g % 3 == 1:
                    emit(2, 1 << rng.randrange(8))
                    emit(0, rng.randrange(256))
                    emit(2, 1 << rng.randrange(8))
                    emit(12, rng.randrange(1, 128)*2+1)
                    emit(3)
                    emit(5, rng.randrange(1, 8))
                    emit(4)
                    emit(3)
                    emit(1, rng.randrange(256))
                    emit(4)
                if family == "straggler" and local == (g+1)%3+1:
                    for _ in range(12):
                        emit(rng.choice([1, 5, 12]), rng.randrange(256))
                emit(5, rng.randint(1, 7))
                emit(11, g=g)
                emit(8, g=g)
            emit(10)
            rom.update({256*w+p: op for p, op in enumerate(words)})
    return dict(family=family, seed=seed, rom=rom, mem=mem, delay=delay, limit=LIMIT)


def drive(case):
    return bus.drive(case, *SHAPE)


def account_work(events):
    # Called after all 96 result words and all eight END events are verified.
    return len({(t.event >> 2) & 1 for t in events if t.event is not None})


class Cluster:
    def __init__(self, case):
        self.case = case
        self.pc, self.active, self.served = [0]*8, [255]*8, [0]*8
        self.reg, self.stack = [[0]*8 for _ in range(8)], [[] for _ in range(8)]
        self.waiting, self.inflight, self.shared = {}, {}, {}
        self.barriers, self.writes, self.finished = set(), set(), set()
        self.overlap = self.out_of_order = False

    def arrive(self, c, tag, addr):
        g = self.inflight.pop(tag)
        if g == 1 and self.inflight.get(tag-1) == 0:
            self.out_of_order = True
        self.shared[tag] = g, self.case["mem"][addr]

    def step(self, c, read, event):
        if event is None:
            require(not read, "read without COPY")
            return
        w, p, mask = event & 7, event >> 3 & 255, event >> 11 & 255
        b = w//4
        require(w not in self.finished and w not in self.waiting, f"warp {w} ended or blocked")
        require(p == self.pc[w], f"warp {w} expected PC {self.pc[w]}")
        insn = self.case["rom"][w*256+p]
        op, imm, g = insn & 15, insn >> 4 & 255, insn >> 12
        tag = b*2+g%2
        require(read == ((tag, imm) if op == 6 else None), "copy traffic")
        reg = self.reg[w]
        self.pc[w] += 1
        if op in (0, 1, 5, 12):
            self.overlap |= bool(self.inflight)
            old = reg.copy()
            for i in lanes(self.active[w]):
                reg[i] = {0: old[i]+imm, 1: old[i] ^ imm, 5: old[i ^ (imm & 7)],
                          12: old[i]*imm}[op] & 255
        elif op == 2:
            self.stack[w].append(self.active[w])
            self.active[w] &= sum(1 << i for i, x in enumerate(reg) if x & imm)
        elif op == 3:
            self.active[w] ^= self.stack[w][-1]
        elif op == 4:
            self.active[w] = self.stack[w].pop()
        elif op == 6:
            require(g < 2 or (b, 8, g-2) in self.barriers, "slot generation still in use")
            self.inflight[tag] = g
        elif op in (7, 8):
            barrier = b, op, g
            if op == 7:
                require(all(self.pc), "not all warps resident", "MECHANISM_FAIL")
                require(self.shared.get(tag, (-1,))[0] == g, "READY before response")
            self.waiting[w] = barrier
            if list(self.waiting.values()).count(barrier) == 4:
                self.barriers.add(barrier)
                for i in range(b*4, b*4+4):
                    del self.waiting[i]
        elif op == 9:
            require(mask and not mask & self.served[w], "empty or repeated lane mask")
            banks = set()
            for i in lanes(mask):
                j = (i*imm+w%4)%8
                require(j%4 not in banks, "bank oversubscribed")
                banks.add(j%4)
                reg[i] ^= self.shared[tag][1] >> (8*j) & 255
            self.served[w] |= mask
            if self.served[w] == 255:
                self.served[w] = 0
            else:
                self.pc[w] -= 1
        elif op == 11:
            require(8*g+w not in self.writes, "duplicate output")
            self.writes.add(8*g+w)
        else:
            self.finished.add(w)
        require(op == 9 or mask == self.active[w], f"warp {w} wrong active mask at {p}")
        require(event >> 19 == int.from_bytes(reg, "little"), f"warp {w} value at {p}")

    def finish(self, c):
        require(len(self.finished) == 8 and len(self.barriers) == 4*GENERATIONS and
                self.writes == set(range(8*GENERATIONS)), "incomplete warps, barriers or writes")
        require(self.overlap, "no compute overlap", "MECHANISM_FAIL")
        require(self.case["family"] != "straggler" or self.out_of_order,
                "no reversed DMA responses", "MECHANISM_FAIL")
        return dict(barriers=len(self.barriers), writes=len(self.writes), reversed_dma=self.out_of_order)


def check(case, events):
    return bus.check_bus(case, events, Cluster(case), account_work)
