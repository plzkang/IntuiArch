"""Full packet switch with shared occupancy and live two-level scheduling."""
from random import Random
import re


TOP = "packet_switch"
FAMILIES = ("incast", "lengths", "isolation", "migration")
WORK_UNIT = "payload bytes"
LIMIT = 800
SPEC = """T07 Model. Implement a store-and-forward 2x2 packet switch in connected RTL modules.
module packet_switch(
 input clk, rst, input [1:0] inject, input [33:0] ingress,
 input [1:0] grant, input [1:0] double_weight, input bias,
 output [1:0] send, mark, output [33:0] egress, output done
);
Synchronous active-high reset. Sample transfers and outputs on rising edges.
Cycle 0 is the first edge after reset. Lane p occupies [17*p +:17] on both
buses. A beat is {ID[4:0],tenant,flow,destination,end_of_packet,payload[7:0]}.
Each packet has 1, 2, 4 or 8 beats, with the same ID, tenant, flow and destination.
Only the final beat has end_of_packet=1. Each ingress p transmits 16 packets
back-to-back from cycle 0, IDs 2*i+p for i=0..15, then stops. Capture every
inject[p] beat without backpressure. Up to 30 packets target one destination.
Both outputs may need different packets from the same ingress on the same
edge, including while two new input packets finish.
The DUT owns all packet storage. A packet becomes resident on the edge AFTER
its last input transfer. It remains resident through its last output edge.

For each idle output p, consider all resident packets for that destination.
Within each tenant, pick the smallest (flow XOR bias), breaking ties by
smallest ID. Among these heads choose the smallest service rank, breaking ties
by smallest head ID. Service rank for tenant t is the number of payload bytes
already sent for t on p since reset, multiplied by (double_weight[t]?1:2).
For example, 4 bytes at double weight ties 2 bytes at normal weight. Reapply
the current weights to the entire history. Use current bias and weights on
the actual starting edge even if priority changed while waiting.

Each port has its own bucket of 8 tokens, initially full. A start opportunity
requires an idle output, a winner, grant[p]=1 and enough tokens for the whole
winning packet. No other packet can bypass it. Miss at most four opportunities
between starts. Non-opportunities preserve the miss count. On starting, reserve
one token per beat and send the first beat immediately. Send all remaining
beats on successive granted edges, in order, without interleaving. No transfer
without grant. At the end of every odd cycle, after reservations, add one
token to each bucket capped at 8, even during stalls.

Assert send[p] for a transfer, reproducing the complete 17-bit input beat.
On all beats of that packet set mark[p] to the decision at packet start:
at least 16 packets resident across both outputs before that edge. Include
any packets retiring on that edge and exclude same-edge input completions.
Idle egress and mark bits are ignored. The ports must send simultaneously
at least once. In isolation, output 1 must also send while output 0 is blocked.
Pulse done for one separate cycle after all 32 packets drain, no later than
cycle 799, then remain idle. Port 1 P99 delay from final ingress to final
egress edge (nearest rank) must be <=640 cycles.

In incast all arrivals precede service, weights are static, and both tenants
are initially backlogged on port 0. After every port-0 packet completion
through the first tenant emptying, the two service ranks must differ by at
most 16 normalized bytes. Other cases exercise mixed lengths, independent
grant stalls, destination changes, live weights and changing flow priority.
Count delivered payload bytes. Supplemental tests use the same rules.
"""


def packet(i, tenant, flow, dest, payload):
    header = i << 12 | tenant << 11 | flow << 10 | dest << 9
    return [header | (int(j + 1 == len(payload)) << 8) | b for j, b in enumerate(payload)]


def arrivals(packets):
    clocks = [0, 0]
    times = []
    for i, words in enumerate(packets):
        clocks[i % 2] += len(words)
        times.append(clocks[i % 2] - 1)
    return times


def make_case(family, seed):
    if family not in FAMILIES:
        raise ValueError(family)
    rng = Random(f"Full/switch32/{family}/{seed}")
    packets = []
    for i in range(32):
        lane = i % 2
        tenant, flow = rng.randrange(2), rng.randrange(2)
        length = rng.choice((1, 2, 4, 8))
        if family == "incast":
            tenant, dest = lane, int(i >= 30)
        elif family == "isolation":
            dest = lane
            if lane and i < 8:
                length = 8
        elif family == "migration":
            dest = lane if i < 2 or i >= 30 else tenant ^ (i // 4 % 2)
        else:
            length = (1, 8)[(i // 2 + lane) % 2]
            dest = lane if i < 2 or i >= 30 else rng.randrange(2)
        packets.append(packet(i, tenant, flow, dest, rng.randbytes(length)))
    arrival = arrivals(packets)
    release = max(arrival) + 1 if family == "incast" else max(arrival[:2]) + 1
    base = rng.choice((1, 2))
    controls = []
    for c in range(LIMIT):
        grant = 3 if c >= release else 0
        if family == "isolation":
            grant = 2 if c < 15 else 3
        if family == "lengths" and c > release and c % 9 in (0, 1):
            grant &= ~(1 << rng.randrange(2))
        weight = base ^ (3 if family == "migration" and c // 5 % 2 else 0)
        bias = c // 3 % 2 if family == "migration" else base & 1
        controls.append(grant << 3 | weight << 1 | bias)
    return dict(family=family, seed=seed, packets=packets, controls=controls, arrival=arrival)


def stress_case(case, profile, rng):
    """Mutate a base case in place for the shared stress dispatcher."""
    packets, controls = case["packets"], case["controls"]
    if profile == "bias_churn":
        # At c=1 and c=2 an idle output 0 must distinguish the two flows
        # of one tenant. Waiting a single opportunity changes the winner.
        for i in range(4):
            packets[i] = packet(i, 0, i % 2, i // 2, rng.randbytes(1))
        for c in range(LIMIT):
            controls[c] = 3 << 3 | (c // 3 % 4) << 1 | ((c + 1) % 2)
    elif profile == "blocked_heads":
        # Both heads are blocked. At c=16 packet 4 can start as packet
        # 6 completes at the same ingress and packet 2 retires on port 1.
        for i, n in enumerate((1, 1, 8, 8, 4, 8, 4, 8)):
            packets[i] = packet(i, 0, int(i < 2), int(i in (2, 3, 5, 7)), rng.randbytes(n))
        for c in range(LIMIT):
            controls[c] = (2 if c < 16 else 3) << 3
    elif profile == "dual_boundary":
        # Starting with exactly 16 residents, both outputs may select the
        # same ingress, then switch to the other while both inputs finish.
        for i in range(32):
            packets[i] = packet(i, 0, i % 2, (i ^ (i >> 1)) & 1, rng.randbytes(1))
        for c in range(LIMIT):
            controls[c] = (24 if c >= 8 else 0) | (c & 1)
    elif profile == "random_arbitration":
        # The first pair can start together. The last pair maintains the
        # per-destination bound even if all intermediate packets converge.
        routes = rng.sample([0, 1], 2) + [rng.randrange(2) for _ in range(28)] + rng.sample([0, 1], 2)
        for i, dest in enumerate(routes):
            length = 1 if i < 2 else rng.choice((1, 2, 4, 8))
            packets[i] = packet(i, rng.randrange(2), rng.randrange(2), dest, rng.randbytes(length))
        bias = weight = change_bias = change_weight = 0
        for c in range(LIMIT):
            if c == change_bias:
                bias ^= 1
                change_bias += rng.randint(1, 5)
            if c == change_weight:
                weight ^= rng.randint(1, 3)
                change_weight += rng.randint(1, 7)
            grant = rng.randrange(4) if c > 2 and c % 5 in (0, 1) else 3
            controls[c] = grant << 3 | weight << 1 | bias
    else:
        raise ValueError(profile)
    case["arrival"] = arrivals(packets)


def drive(case):
    lanes = [[b for packet in case["packets"][p::2] for b in packet] for p in range(2)]
    count = max(map(len, lanes))
    init = []
    for i in range(count):
        val = sum(l[i] << (17*p) for p, l in enumerate(lanes) if i < len(l))
        mask = sum(1 << p for p, l in enumerate(lanes) if i < len(l))
        init.append(f"    packets[{i}]=36'h{(mask << 34 | val):09x};")
    changes = [f"      {i}: {{grant,double_weight,bias}}=5'h{x:x};"
               for i, x in enumerate(case["controls"]) if i == 0 or x != case["controls"][i-1]]
    return f"""module tb;
 reg clk=0,rst=1;
 reg [1:0] inject=0,grant=0;
 reg [33:0] ingress=0,observed;
 reg [35:0] packets[0:{count-1}];
 reg [1:0] double_weight=0;
 reg bias=0;
 wire [1:0] send,mark;
 wire [33:0] egress;
 wire done;
 packet_switch dut(.*);
 always #5 clk=~clk;
 integer c,p,stop_at;
 initial begin
""" + "\n".join(init) + f"""
   repeat(3) @(negedge clk);
   rst=0; stop_at={LIMIT};
   for(c=0;c<stop_at;c=c+1) begin
     {{inject,ingress}}=c<{count}?packets[c]:36'b0;
     case(c)
""" + "\n".join(changes) + f"""
     endcase
     @(posedge clk);
     observed=0;
     for(p=0;p<2;p=p+1) if(send[p]) observed[17*p+:17]=egress[17*p+:17];
     $display("S %h %h %h %h",done,send,mark & send,observed);
     if(done && stop_at=={LIMIT}) stop_at=c+5;
     @(negedge clk);
   end
   $finish(0);
 end
endmodule
"""


def observe(stdout):
    events = []
    for c, line in enumerate(stdout.splitlines()):
        match = re.fullmatch(r"S ([01]) ([0-3]) ([0-3]) ([0-9a-fA-F]{9})", line)
        if not match:
            raise ValueError(f"cycle {c}: malformed or unknown switch output")
        done, send, mark, data = (int(x, 16) for x in match.groups())
        lanes = {p: data >> (p*17) & 131071 for p in range(2) if send >> p & 1}
        if mark & ~send or data != sum(word << (17*p) for p, word in lanes.items()):
            raise ValueError(f"cycle {c}: noncanonical inactive data")
        events.append((done, mark, lanes))
    return events


def activity_window(events):
    return 0, len(events)-4


def account_work(events):
    return sum(len(lanes) for _, _, lanes in events)


def check(case, events):
    packets = case["packets"]
    arrivals_at = [[] for _ in range(max(case["arrival"])+1)]
    for i, edge in enumerate(case["arrival"]):
        arrivals_at[edge].append(i)
    queues = [set(), set()]
    service = [[0, 0], [0, 0]]
    delay = [[], []]
    missed, tokens, flight = [0, 0], [8, 8], [None, None]
    peak = parallel = spread = isolated = same_source = dual_retire_arrive = 0
    fair = case["family"] == "incast"

    def tenant(i):
        return packets[i][0] >> 11 & 1

    def fail(reason, status="BEHAVIOR_FAIL"):
        return dict(status=status, detail=f"cycle {c}: {reason}", cycles=c+1, work=0)

    for c, (done, mark, lanes) in enumerate(events[:LIMIT]):
        if set(lanes) - {0, 1} or mark & ~sum(1 << p for p in lanes) or done not in (0, 1):
            return fail("invalid transfer mask")
        occupancy = sum(map(len, queues))
        peak = max(peak, occupancy)
        if done:
            if lanes or c < len(arrivals_at) or occupancy or events[c+1:] != [(0, 0, {})]*4:
                return fail("premature drain or missing quiet guard")
            if not parallel or case["family"] == "isolation" and not isolated:
                return fail("no concurrent or isolated service", "MECHANISM_FAIL")
            p99 = [sorted(d)[(99*len(d)-1)//100] if d else 0 for d in delay]
            if p99[1] > 640:
                return fail(f"isolation P99 {p99}", "QOS_FAIL")
            return dict(status="PASS", detail="", cycles=c+1, work=account_work(events),
                        peak=peak, parallel=parallel, p99=p99, tenant_bytes=service,
                        same_source=same_source, dual_retire_arrive=dual_retire_arrive,
                        incast_max_spread=spread, isolated_beats=isolated)
        control = case["controls"][c]
        weights, bias = control >> 1 & 3, control & 1
        if len(lanes) == 2:
            parallel += 1
            same_source += not ((lanes[0] ^ lanes[1]) & (1 << 12))
            if c < len(arrivals_at) and len(arrivals_at[c]) == 2:
                dual_retire_arrive += bool(lanes[0] & lanes[1] & (1 << 8))
        isolated += int(1 in lanes and not (control >> 3 & 1))
        for p, q in enumerate(queues):
            grant = control >> (3+p) & 1
            if flight[p] is None and q and grant:
                heads = {}
                for i in q:
                    rank = ((packets[i][0] >> 10 & 1) ^ bias, i)
                    t = tenant(i)
                    if t not in heads or rank < heads[t]:
                        heads[t] = rank
                t = min(heads, key=lambda t: (service[p][t]*(2-(weights >> t & 1)), heads[t][1]))
                i = heads[t][1]
                if tokens[p] >= len(packets[i]):
                    if p in lanes:
                        tokens[p] -= len(packets[i])
                        flight[p] = (i, 0, occupancy >= 16)
                        missed[p] = 0
                    else:
                        missed[p] += 1
                        if missed[p] > 4:
                            return fail(f"port {p}: missed fifth opportunity", "QOS_FAIL")
            if bool(p in lanes) != bool(flight[p] and grant):
                return fail(f"port {p}: grant, token or packet continuity")
            if p in lanes:
                i, j, marked = flight[p]
                if lanes[p] != packets[i][j]:
                    return fail(f"port {p}: expected ID {i} beat {j}, got ID {lanes[p]>>12}")
                if (mark >> p & 1) != marked:
                    return fail(f"port {p}: wrong congestion mark")
                service[p][tenant(i)] += 1
                if j+1 < len(packets[i]):
                    flight[p] = (i, j+1, marked)
                else:
                    flight[p] = None
                    q.remove(i)
                    delay[p].append(c-case["arrival"][i])
                    if p == 0 and fair:
                        ranks = [b*(2-(weights >> t & 1)) for t, b in enumerate(service[p])]
                        spread = max(spread, abs(ranks[0]-ranks[1]))
                        if spread > 16:
                            return fail("normalized tenant byte share", "QOS_FAIL")
                        fair = len({tenant(k) for k in q}) == 2
            tokens[p] = min(8, tokens[p]+(c % 2))
        if c < len(arrivals_at):
            for i in arrivals_at[c]:
                queues[packets[i][0] >> 9 & 1].add(i)
    return dict(status="QOS_FAIL", detail="missing done", work=0, cycles=len(events))
