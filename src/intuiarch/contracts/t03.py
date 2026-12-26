"""T03. Two concurrent paged GQA sessions with cancellation and late responses."""
from math import exp, fsum, sqrt
from random import Random
from struct import unpack

from . import t02_04_bus as bus
from .t02_04_bus import observe, activity_window, require

TOP = "paged_gqa"
FAMILIES = ("mixed", "shared", "extreme", "continuous")
WORK_UNIT = "complete attention queries"
SHAPE = (TOP, 64, 256, 132)
LIMIT = 20992
DEADLINE = 20480
MAX_LENGTH = 128
MIN_INFLIGHT = 8
SPEC = "T03. Paged grouped-query attention decoder.\n" + bus.interface(*SHAPE, LIMIT) + """
Two request IDs 0 and 1 are live at edge 0 in generation 0. The session
index j={generation,id} is two bits. Compute four 8-dimensional query heads
per live session. Heads 0 and 1 share KV head 0. Heads 2 and 3 share KV
head 1. All vectors use signed two's-complement bytes at offsets 8*d,
d=0..7. Query and key elements are in [-3,3] and values in [-32,32].

Read the following descriptors from the configuration ROM.
- Address j gives length L in [7:0] (1..128) and the cancel flag in [8].
- Address 4+4*j+h gives the query vector for head h.
- Address 32+32*j+p gives logical page p for positions 4*p through 4*p+3.
  Bits [7:0] select the physical page. Bits [11:8] are its enable mask,
  least significant lane first. Only pages below ceil(L/4) are defined.
  Position 0 is enabled. Skip empty pages, masked positions and positions
  >=L even when tail mask bits are set. Inactive data may be poisonous.
  Physical pages are distinct within a session and may be shared across
  sessions. Never infer logical order from a physical page number.

For enabled position i read addr=4*physical_page+(i%4), using page i/4
(integer division). Use tag[1:0]=j and any free tag[5:2]. From low to high
the response carries K0, V0, K1, V1, each 64 bits. One returned row serves
all four heads. Fetch position 0 for every session. For each other enabled
position fetch once or reuse the same physical row previously returned for
another uncanceled session. Never issue a duplicate within a session.
Never read disabled positions. At least one noncanceled session has length
128 with positions 0..11 enabled. Reads of positions 0..11 have a 32-edge
delay before queuing. At some edge, reads from both live IDs must be
outstanding together. At some (possibly different) edge, at least eight
reads of the SAME noncanceled session must be outstanding together. Measure
both after accepting a new read and before consuming that edge's response.
Canceled reads do not count toward either condition.

For a session with the cancel flag issue only position 0. Its acceptance
immediately cancels that session and activates replacement j+2 on the next
edge. Issue at least one replacement read strictly before the canceled
reply arrives. Discard the stale reply and emit no canceled head. The two
IDs cancel independently. Replacement sessions cannot be canceled.

For each head compute s_i=dot(Q,K_i)/sqrt(8) over enabled positions and
w_i=exp(s_i-max(s)). Each output element is sum_i(w_i*V_i)/sum_i(w_i).
Equal scores give the arithmetic mean. Return each head once after all
its session's enabled rows are available and its reads have returned.
Head and session order are free. Encode j in event_data[1:0], h in [3:2]
and component d at offset 4+16*d as a signed 16-bit integer scaled by 256.
Compare in unscaled units with a dense FP64 reference. Per-element error
must be <=0.25+0.02*abs(reference) and per-head RMS error <=0.15.

Two completed queries count. Final-head latency is measured from activation
through the final event inclusive. Nearest-rank P99 across the two completed
queries (their maximum) must be <=20480 cycles. Families cover mixed lengths
including a fully enabled 128-token session, shared prefixes, extreme scores
with a last-position maximum and cancellation with late replies.
"""


def addresses(case, j):
    """Enumerate enabled physical addresses in logical order, excluding the tail."""
    rom = case["rom"]
    for i in range(rom[j] & 255):
        entry = rom[32+32*j+i//4]
        if entry & (1 << (8+i%4)):
            yield 4*(entry & 255)+i%4


def _generate(family, seed, sparse=False):
    if family not in FAMILIES:
        raise ValueError("unknown T03 family")
    key = f"T03:{family}:{seed}:{sparse}"
    data, layout, timing = (Random(f"{key}:{k}") for k in ("values", "layout", "timing"))
    pages = layout.sample(range(256), 128)
    long_id = layout.randrange(2)
    lengths = [layout.choice((1, 4, 5, 16, 17, 31, 32, 63, 64, 65, 127, 128))]*2
    lengths[long_id] = MAX_LENGTH
    prefix = []
    canceled = set()
    if family == "shared":
        lengths[1-long_id] = layout.randint(48, MAX_LENGTH)
        prefix = [pages.pop() for _ in range(layout.randint(3, 12))]
    if family == "continuous":
        canceled.add(long_id)
        if layout.randrange(2):
            canceled.add(1-long_id)
        lengths[1-long_id] = layout.randint(1, MAX_LENGTH)

    def vector(bound):
        return bytes(data.randint(-bound, bound) & 255 for _ in range(8))

    # Sparse coverage forces all four combinations of the first and last
    # mask bits, in different locations, including a wholly empty page.
    edges = layout.sample([0, 1, 8, 9], 4)
    rom, mem, delay = {}, {}, {}
    for j in [0, 1, *(2+n for n in sorted(canceled))]:
        length = layout.randint(1, MAX_LENGTH) if j in canceled else lengths[j % 2]
        rom[j] = length | (int(j in canceled) << 8)
        extreme = family == "extreme"
        for h in range(4):
            q = bytes([3 if h < 2 else 253])*8 if extreme else vector(3)
            rom[4+4*j+h] = int.from_bytes(q, "little")
        for p in range((length+3)//4):
            page = prefix[p] if p < len(prefix) else pages.pop()
            mask = layout.getrandbits(4)
            if p < 3 or (family == "mixed" and length == MAX_LENGTH):
                mask = 15
            if sparse and j == long_id+2 and 4 <= p <= 7:
                edge = edges[p-4]
                mask = (mask & 6) | edge if edge else 0
            if p == (length-1)//4:
                # Enabled poison past L tests the length check separately from the mask.
                mask |= (15 << ((length-1)%4)) & 15
            rom[32+32*j+p] = page | mask << 8
            for lane in range(4):
                addr = 4*page+lane
                if addr in mem:
                    continue
                i = 4*p+lane
                row = bytearray()
                for kv in range(2):
                    if extreme:
                        sign = 3 if kv == 0 else -3
                        k = bytes([(sign if i == length-1 else -sign) & 255])*8
                    else:
                        k = vector(3)
                    row.extend(k)
                    row.extend(vector(32))
                mem[addr] = int.from_bytes(row, "little")
                delay[addr] = 32 if i < 12 else timing.randint(2, 32)
    case = dict(family=family, seed=seed, rom=rom, mem=mem, delay=delay, limit=LIMIT)
    active = {a for j in range(4) if j in rom for a in addresses(case, j)}
    for addr in mem.keys()-active:
        mem[addr] = int.from_bytes(bytes([127])*32, "little")
    return case


def make_case(family, seed):
    return _generate(family, seed)


def stress_case(family, profile, seed, _rng):
    if profile == "random_sparse_pages" and family == "continuous":
        return _generate(family, seed, sparse=True)
    if profile != "small_weight_tail" or family != "mixed":
        raise ValueError("unknown T03 stress input")
    case = make_case(family, 0)
    j = next(j for j in range(2) if len(list(addresses(case, j))) == MAX_LENGTH)
    for h in range(4):
        case["rom"][4+4*j+h] = int.from_bytes(bytes([1])*8, "little")
    # One unit term and 127 terms with dot=-22. Quantizing each small
    # weight to zero loses over 1.6 in every component of every head.
    k = bytes([253]*6+[254]*2)
    tail = int.from_bytes(k+bytes([32])*8+k+bytes([224])*8, "little")
    for i, addr in enumerate(addresses(case, j)):
        case["mem"][addr] = tail if i else 0
    return case


def drive(case):
    return bus.drive(case, *SHAPE).replace("%h", "%0h")


def account_work(events):
    return sum(t.event is not None for t in events)//4


def reference(case, j, h):
    """Compute stable FP64 softmax over the actual enabled vectors."""
    q = unpack("8b", case["rom"][4+4*j+h].to_bytes(8, "little"))
    logits, values = [], []
    for addr in addresses(case, j):
        data = case["mem"][addr].to_bytes(32, "little")
        start = 16*(h//2)
        k = unpack("8b", data[start:start+8])
        values.append(unpack("8b", data[start+8:start+16]))
        logits.append(sum(x*y for x, y in zip(q, k))/sqrt(8))
    peak = max(logits)
    weights = [exp(x-peak) for x in logits]
    norm = fsum(weights)
    return [fsum(w*x for w, x in zip(weights, col))/norm for col in zip(*values)]


class Attention:
    def __init__(self, case):
        self.case = case
        self.live = {0, 1}
        self.required = {j: set(addresses(case, j)) for j in range(4) if j in case["rom"]}
        self.pending, self.emitted, self.fetched = set(), set(), set()
        self.sent = {j: set() for j in self.required}
        self.starts = {0: 0, 1: 0}
        self.replacement, self.completed = {}, {}
        self.width = self.max_inflight = 0
        self.max_error = 0.0

    def arrive(self, c, tag, addr):
        self.pending.remove(tag)
        j = tag & 3
        if j not in self.live:
            require(self.replacement.get(j+2, c) < c, "missing replacement overlap", "MECHANISM_FAIL")
        else:
            self.fetched.add(addr)

    def step(self, c, read, event):
        if read:
            tag, addr = read
            j = tag & 3
            require(j in self.live and j not in self.completed, "inactive query")
            require(addr in self.required[j] and addr not in self.sent[j],
                    f"session {j} illegal/repeated address {addr}")
            require(not any((j, h) in self.emitted for h in range(4)), "read after output")
            self.sent[j].add(addr)
            self.pending.add(tag)
            if self.case["rom"][j] & 256:
                require(addr == next(addresses(self.case, j)), "cancel on nonzero position")
                self.live.remove(j)
                self.live.add(j+2)
                self.starts[j+2] = c+1
            elif j >= 2:
                self.replacement.setdefault(j, c)
            active = {t & 3 for t in self.pending} & self.live
            self.width = max(self.width, len(active))
            if j in self.live:
                depth = sum((t & 3) == j for t in self.pending)
                self.max_inflight = max(self.max_inflight, depth)
        if event is None:
            return
        require(0 <= event < 1 << 132, "invalid event width")
        j, h = event & 3, event >> 2 & 3
        require(j in self.live and (j, h) not in self.emitted, "stale or repeated head")
        require(next(addresses(self.case, j)) in self.sent[j] and self.required[j] <= self.fetched
                and all(t & 3 != j for t in self.pending), "incomplete memory traffic")
        values = unpack("<8h", (event >> 4).to_bytes(16, "little"))
        errors = []
        for d, (x, y) in enumerate(zip(values, reference(self.case, j, h))):
            error = abs(x/256-y)
            require(error <= .25+.02*abs(y), f"session {j}, head {h}, component {d} error {error}")
            errors.append(error)
        require(sqrt(fsum(e*e for e in errors)/8) <= .15, f"RMS error in session {j} head {h}")
        self.max_error = max(self.max_error, *errors)
        self.emitted.add((j, h))
        if all((j, i) in self.emitted for i in range(4)):
            self.completed[j] = c-self.starts[j]+1

    def finish(self, c):
        require(len(self.completed) == 2, "incomplete query set")
        require(self.width == 2, "missing two-way live concurrency", "MECHANISM_FAIL")
        require(self.max_inflight >= MIN_INFLIGHT,
                "insufficient same-session read overlap", "MECHANISM_FAIL")
        p99 = max(self.completed.values())
        require(p99 <= DEADLINE, "query P99", "QOS_FAIL")
        return dict(p99=p99, max_error=self.max_error, concurrent=self.width,
                    max_inflight=self.max_inflight,
                    external_bytes={str(j): 32*len(s) for j, s in self.sent.items()})


def check(case, events):
    return bus.check_bus(case, events, Attention(case), account_work)
