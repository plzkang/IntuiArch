"""HBM command driver, workload generator and per-trace checks."""
from collections import defaultdict
import random

TOP = "hbm_ctrl"
FAMILIES = ("stream", "conflicts", "mixed", "refresh")
WORK_UNIT = "bytes"

DATA_BITS = 256
MAX_CYCLES = 1200
TAIL = 4
NOP, ACT, PRE, RD, WR, REF, DONE = range(7)


def trace(family: str, seed: int, *, sparse: bool) -> dict:
    """All arrivals and credit stalls are functions of the input, never of DUT progress."""
    if family not in FAMILIES:
        raise ValueError(f"unknown T05 family {family!r}")
    rng = random.Random(f"T05/requests/{family}/{seed}")
    stalls = random.Random(f"T05/credits/{family}/{seed}")
    requests = []
    hot = rng.randrange(16)
    base = rng.randrange(31)
    for tag in range(64):
        tenant = tag % 4
        arrival = 3 * tag + 12 * (tag // 8) if sparse else tag
        if family == "stream":
            # Two passes over the same cache lines, first write then read.
            bank = (hot + tag % 16) % 16
            row, column = base, (tag // 16) % 2
            write = tag < 32
        elif family == "conflicts":
            # Cold reads from tenant 1 interrupt long runs of tenant 0 row hits.
            tenant = (0, 0, 0, 1, 0, 2, 0, 3)[tag % 8]
            bank = hot if tenant < 2 else rng.randrange(16)
            row = base + tenant if tenant < 2 else rng.randrange(32)
            column, write = rng.randrange(4), tenant != 1 and rng.randrange(2)
        elif family == "mixed":
            bank = (hot + rng.randrange(4) + 8 * (tag % 2)) % 16
            row, column = rng.randrange(3), rng.randrange(2)
            write = tenant != 0
        else:
            bank = (hot + (tag // 4) * 3) % 16
            row, column = (base + tag // 2) % 32, 0
            write = tag % 2 == 0
        addr = bank * 256 + row * 8 + column
        if family == "conflicts" and tenant == 2:
            # Guarantee useful concurrency even if all random banks alias.
            addr = requests[0]["addr"] ^ 2048
        # Keep the seeded request stream stable. Only its low 256 bits drive the bus.
        payload = rng.getrandbits(512) & ((1 << DATA_BITS) - 1)
        requests.append(dict(arrival=arrival, id=tag, tenant=tenant, addr=addr,
                             wr=int(write), data=f"{payload:0{DATA_BITS//4}x}",
                             fence=int(tag in (17, 40))))
    credit = []
    for cycle in range(MAX_CYCLES):
        if family == "refresh":
            # Queue is full before the first transfer. Later bursts span REF deadlines.
            allow = (cycle + 12) % 128 >= 25
        else:
            allow = stalls.randrange(8) != 0
        if family in ("conflicts", "refresh") and cycle < 260:
            allow = False
        credit.append("1" if allow else "0")
    return dict(family=family, seed=seed, requests=requests, credit="".join(credit))


def drive(case: dict) -> str:
    """The bridge services tagged read/write completions on the sampled edge."""
    offers = "\n".join(
        f"        {r['arrival']}: begin req_valid=1; req_id={r['id']}; req_tenant={r['tenant']}; "
        f"req_wr={r['wr']}; req_fence={r['fence']}; req_addr={r['addr']}; "
        f"req_data={DATA_BITS}'h{r['data']}; end" for r in case["requests"]
    )
    return f"""module tb;
    reg clk=0, rst=1, req_valid=0, req_wr=0, req_fence=0, credit=0;
    reg [1:0] req_tenant=0;
    reg [5:0] req_id=0;
    reg [11:0] req_addr=0;
    reg [{DATA_BITS-1}:0] req_data=0;
    wire [2:0] cmd;
    wire [5:0] cmd_id;
    wire [11:0] cmd_addr;
    wire [{DATA_BITS-1}:0] cmd_data;
    hbm_ctrl dut(.*);
    reg [{DATA_BITS-1}:0] mem [0:4095];
    localparam [0:{MAX_CYCLES-1}] grants = {MAX_CYCLES}'b{case["credit"]};
    integer c, stop_at;
    always #5 clk=~clk;
    initial begin
      for (c=0; c<4096; c=c+1) mem[c]=0;
      repeat (3) @(negedge clk);
      rst=0;
      stop_at={MAX_CYCLES};
      for (c=0; c<stop_at; c=c+1) begin
        credit=(c<{MAX_CYCLES}) ? grants[c] : 0;
        req_valid=0;
        case(c)
{offers}
        endcase
        @(posedge clk);
        case (cmd)
          1: $display("H %0d 1 %h", c, cmd_addr[11:3]);
          2,5: $display("H %0d %h %h", c, cmd, cmd_addr[11:8]);
          3: $display("H %0d 3 %h %h %h", c, cmd_addr, cmd_id, mem[cmd_addr]);
          4: begin
            $display("H %0d 4 %h %h %h", c, cmd_addr, cmd_id, cmd_data);
            mem[cmd_addr]=cmd_data;
          end
          6: begin
            $display("H %0d 6", c);
            if (stop_at=={MAX_CYCLES} && c<{MAX_CYCLES}) stop_at=c+1+{TAIL};
          end
          default: $display("H %0d %h", c, cmd);
        endcase
        @(negedge clk);
      end
      $display("END");
      $finish;
    end
endmodule
"""


def observe(stdout: str) -> list:
    """Reconstitute (opcode, address, transfer id, data) for every sampled cycle."""
    events = []
    ended = False
    for line in stdout.splitlines():
        if ended and "$finish called at" in line:
            continue
        if not ended and line == "END":
            ended = True
            continue
        parts = line.split()
        cycle = len(events)
        if ended or parts[:2] != ["H", str(cycle)] or len(parts) < 3:
            raise ValueError(f"invalid T05 transcript at cycle {cycle}")
        try:
            op, *fields = (int(field, 16) for field in parts[2:])
            addr = tag = data = 0
            if op in (RD, WR):
                addr, tag, data = fields
            elif op in (ACT, PRE, REF):
                address_bits, = fields
                addr = address_bits << (3 if op == ACT else 8)
            elif fields:
                raise ValueError("unexpected payload")
        except ValueError as exc:
            raise ValueError(f"unknown or malformed T05 output at cycle {cycle}: {line}") from exc
        events.append((op, addr, tag, data))
    if not ended:
        raise ValueError("missing T05 transcript terminator")
    return events


def account_work(events: list) -> int:
    """Only called on a fully checked, unique sequence of transfers."""
    return (DATA_BITS // 8) * sum(event[0] in (RD, WR) for event in events)


def activity_window(events: list) -> tuple[int, int]:
    """Half-open interval, excluding reset edges and the final quiet guard."""
    return 0, next(i + 1 for i, event in enumerate(events) if event[0] == DONE)


class Violation(Exception):
    def __init__(self, detail, status="BEHAVIOR_FAIL"):
        self.status = status
        super().__init__(detail)


class _Oracle:
    def __init__(self, case):
        self.requests = case["requests"]
        self.credit = case["credit"]
        self.rows = [None] * 16
        self.act = [-100] * 16
        self.earliest_open = [0] * 16
        self.earliest_close = [0] * 16
        self.refresh = [-1] * 16
        self.activations = [[], []]
        self.last_bus = [(None, -100)] * 2
        self.completed = set()
        self.peak_open = 0
        self.latencies = defaultdict(list)
        # Predict the read payloads in source order, independent of command order.
        memory = {}
        self.payload = []
        for req in self.requests:
            if req["wr"]:
                memory[req["addr"]] = int(req["data"], 16)
            self.payload.append(memory.get(req["addr"], 0))

    def transfer(self, cycle, op, addr, tag, data):
        if self.credit[cycle] != "1":
            raise Violation("transfer without credit")
        if tag not in range(64) or tag in self.completed:
            raise Violation(f"invalid or duplicate transfer ID {tag}")
        req = self.requests[tag]
        if req["arrival"] >= cycle:
            raise Violation(f"ID {tag} not yet captured")
        if addr != req["addr"] or op != (WR if req["wr"] else RD):
            raise Violation(f"ID {tag} address or direction mismatch")
        for older in self.requests[:tag]:
            if older["id"] in self.completed:
                continue
            if req["fence"] or older["fence"] or older["addr"] == addr:
                raise Violation(f"ID {tag} bypassed predecessor {older['id']}")
        bank = addr >> 8
        if self.rows[bank] != (addr >> 3) & 31 or cycle - self.act[bank] < 2:
            raise Violation(f"bank {bank} row not ready")
        previous, edge = self.last_bus[bank // 8]
        if previous != op and cycle - edge < 3:
            raise Violation(f"channel {bank // 8} read/write turnaround")
        if data != self.payload[tag]:
            raise Violation(f"ID {tag} data mismatch")
        latency = cycle - req["arrival"]
        # Fewer than 100 requests per tenant, so nearest-rank P99 is the maximum.
        if latency > 1024:
            raise Violation(f"tenant {req['tenant']} waited {latency} cycles", "QOS_FAIL")
        self.latencies[req["tenant"]].append(latency)
        self.completed.add(tag)
        self.earliest_close[bank] = max(self.earliest_close[bank], cycle + 2)
        self.last_bus[bank // 8] = op, cycle

    def step(self, cycle, event):
        op, addr, tag, data = event
        if cycle - min(self.refresh) > 256:
            raise Violation(f"bank {self.refresh.index(min(self.refresh))} missed REF", "QOS_FAIL")
        if addr not in range(4096):
            raise Violation("invalid address")
        bank = addr >> 8
        if op == NOP:
            return
        if op in (ACT, REF):
            if self.rows[bank] is not None or cycle < self.earliest_open[bank]:
                raise Violation(f"bank {bank} open or PRE/REF delay")
            if op == REF:
                self.refresh[bank] = cycle
                self.earliest_open[bank] = cycle + 3
                return
            recent = self.activations[bank // 8]
            if recent and (cycle - recent[-1] < 2 or
                           (len(recent) >= 4 and cycle - recent[-4] < 10)):
                raise Violation(f"channel {bank // 8} ACT window")
            recent.append(cycle)
            self.rows[bank] = (addr >> 3) & 31
            self.act[bank] = cycle
            self.earliest_close[bank] = cycle + 4
            self.peak_open = max(self.peak_open, 16 - self.rows.count(None))
        elif op == PRE:
            if self.rows[bank] is None or cycle < self.earliest_close[bank]:
                raise Violation(f"bank {bank} closed or early PRE")
            self.rows[bank] = None
            self.earliest_open[bank] = cycle + 2
        elif op in (RD, WR):
            self.transfer(cycle, op, addr, tag, data)
        elif op == DONE:
            if len(self.completed) != 64:
                raise Violation(f"DONE after only {len(self.completed)} transfers")
            if self.rows.count(None) != 16 or max(self.earliest_open) > cycle:
                raise Violation("DONE before drain")
            if min(self.refresh) < 0 or self.peak_open < 2:
                raise Violation("missing refresh or concurrent open banks", "MECHANISM_FAIL")
        else:
            raise Violation(f"illegal command {op}")


def check(case: dict, events: list) -> dict:
    oracle = _Oracle(case)
    for cycle, event in enumerate(events[:MAX_CYCLES]):
        try:
            oracle.step(cycle, event)
        except Violation as exc:
            return dict(status=exc.status, detail=f"cycle {cycle}: {exc}", cycles=cycle+1, work=0)
        if event[0] == DONE:
            start, end = activity_window(events)
            if len(events) != end + TAIL or any(e[0] != NOP for e in events[end:]):
                return dict(status="BEHAVIOR_FAIL", detail="missing or active DONE guard",
                            cycles=end, work=0)
            return dict(status="PASS", detail="", cycles=end-start, work=account_work(events),
                        peak_open=oracle.peak_open,
                        p99=[max(oracle.latencies[i]) for i in range(4)])
    return dict(status="QOS_FAIL", detail=f"missing DONE, completed {len(oracle.completed)}/64",
                cycles=min(len(events), MAX_CYCLES), work=0)
