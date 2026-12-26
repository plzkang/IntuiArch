"""Two-feed depth reconstruction with explicit order identity and restart semantics."""
from collections import Counter
from random import Random
import re

TOP = "dual_depth_book"
FAMILIES = ("many_symbols", "hot_symbol", "retransmit", "snapshot")
STRESS = {"hot_chain": "hot_symbol", "random_recovery": "snapshot"}
WORK_UNIT = "unique incremental publications"
ADD, TRADE, CANCEL, DELETE, REPLACE, RESET, LOAD = range(7)
ORDERS, INCREMENTS, CUTOVER = 256, 1024, 384
GROUP, PERIOD = 4, 64
LIMIT, GUARD = 22528, 4
_WIDTHS = (1, 10, 3, 8, 8, 3, 1, 3, 5)

SPEC = """T12 market data. Reconstruct the best five price levels of both
sides after each unique incremental event. Use two or more connected
synthesizable modules.
module dual_depth_book(
 input wire clk, rst,
 input wire [1:0] in_valid, last, output wire [1:0] in_ready,
 input wire [41:0] msg_a, msg_b,
 input wire out_ready, output wire publish, output wire out_gen,
 output wire [9:0] out_seq, output wire [2:0] out_symbol,
 output wire [79:0] bids, asks, output wire done
);
Rising edges. Synchronous high reset for three edges. Start empty at cycle
zero with generation 0, next sequence 0. Input lane 0 is A, lane 1 is B.
Each head stays until captured on in_valid && in_ready for that lane.
last marks that lane's final offer. Capture both lanes simultaneously at
least once per trace. The two messages may be different or identical.

Each input packs gen[41], seq[40:31], op[30:28], oid[27:20], new_id[19:12],
symbol[11:9], side[8], price[7:5], qty[4:0]. Apply each (gen,seq) exactly
once in contiguous order. A copy may be missing on either lane, but at
least one copy of each event arrives. Duplicates agree bit for bit.
Consecutive groups of four unique messages (including recovery messages)
are scheduled every 64 cycles. The final group may be shorter. Permuted
copies arrive in the first 16 cycles of their group. Old generation-0
duplicates may also arrive during generation 1. A blocked lane cannot
advance past its head. Each capture is due within 32 cycles of its original
scheduled time, including queueing.

There are 256 order IDs (0..255), eight symbols (0..7), prices 1..7, quantities
1..31, bid side 0 and ask side 1. Updates identify the correct symbol and
side. IDs may be reused. For each unique incremental message:
  0 ADD inserts an inactive oid.
  1 TRADE and 2 CANCEL subtract qty at the stored price, removing at zero.
  3 DELETE removes the entire order.
  4 REPLACE atomically removes oid and inserts an inactive new_id at the
    new price and qty on the same symbol and side. The price may be unchanged.
All operations are legal. Price is ignored for 1..3, qty for 3, and new_id
for all except 4. Publish even when the visible depth is unchanged.

Every trace has 1024 increments. Ordinary traces stay in generation 0.
Recovery traces have 384 generation-0 increments (seq 0..383). After all
their publications, apply generation 1 seq 0 (op 5 RESET) to clear the
book. Then apply 256 silent snapshot adds (op 6 LOAD, seq 1..256) covering
all order IDs, followed by 640 generation-1 increments (seq 257..896).
Capture may run ahead of publication. Never apply a stale copy to the new
book. RESET and LOAD produce no publication.

Offer publish, out_gen, out_seq and out_symbol with both sides AFTER the
event. Aggregate remaining quantity by price on that symbol. Omit empty
levels. Bids descend, asks ascend. Each side packs up to five levels with
level i at [16*i +:16] as {3-bit price,13-bit total}, best in low bits,
zero padding above. Two bids at price 7 with qty 3 and 9 show (7,3) then
(7,12). No offer before all predecessors and the event have been captured.
A publication transfers on publish && out_ready. Keep the offer stable
through a stall. Output ready is low at cycle numbers congruent to 8 mod 13.

Latency from first scheduled copy to delivery has nearest-rank P99 <=128
cycles and maximum <=192. P99 for events without a prefix gap must also be
<=128. For events delayed by a gap, deliver within 96 cycles of the last
missing predecessor's first scheduled copy. Pulse done alone once strictly
after all captures and publications, by cycle 22527, then stay quiet.
"""


def _generation(rng, gen, increments, hot=False, varied=False):
    """Own the generator's live IDs separately from the checker."""
    messages = [(1, 0, RESET, 0, 0, 0, 0, 0, 0)] if gen else []
    live, free = {}, []

    def insert(oid, order, op):
        live[oid] = order
        messages.append((gen, len(messages), op, oid, 0, *order))

    def order():
        return (7 if hot else rng.randrange(8), rng.randrange(2),
                rng.randint(1, 7), rng.randint(1, 31))

    ids = rng.sample(range(ORDERS), ORDERS) if varied else range(ORDERS)
    for oid in ids:
        initial = order() if varied else (7 if hot else oid % 8, oid // 8 % 2,
                                          1 + oid // 16 % 7, rng.randint(1, 31))
        insert(oid, initial, LOAD if gen else ADD)
    for _ in range(increments if gen else increments - ORDERS):
        choices = [TRADE, CANCEL, DELETE]
        if free:
            choices.extend((REPLACE, ADD, ADD))
        op = ADD if len(free) >= 8 else rng.choice(choices)
        if op == ADD:
            insert(free.pop(), order(), ADD)
            continue
        oid = rng.choice(tuple(live))
        sym, side, price, qty = live.pop(oid)
        new = 0
        if op == REPLACE:
            new = free.pop()
            price, qty = rng.randint(1, 7), rng.randint(1, 31)
            live[new] = (sym, side, price, qty)
            free.append(oid)
        elif op == DELETE:
            free.append(oid)
        else:
            reduction = rng.randint(1, qty)
            if reduction == qty:
                free.append(oid)
            else:
                live[oid] = (sym, side, price, qty - reduction)
            qty = reduction
        if varied and op in (TRADE, CANCEL, DELETE):
            price = rng.randint(1, 7)  # lookup must use the stored price
        messages.append((gen, len(messages), op, oid, new, sym, side, price, qty))
    return messages


def _transport(messages, family, wire, varied=False):
    lanes = [[], []]
    for start in range(0, len(messages), GROUP):
        group = messages[start:start+GROUP]
        t = start // GROUP * PERIOD
        if family in ("many_symbols", "hot_symbol") or len(group) == 1:
            for lane in (0, 1):
                order = group[::-1] if lane and family == "hot_symbol" else group
                lanes[lane].extend((t+i, msg) for i, msg in enumerate(order))
        else:
            # A necessary early sequence reaches just one feed after later
            # packets. Duplicate at least one packet on both feeds.
            late = group.pop(wire.randrange(2) if varied else 0)
            masks = [wire.randint(1, 3) for _ in group]
            masks[wire.randrange(len(group))] = 3
            for lane in (0, 1):
                items = [m for m, mask in zip(group, masks) if mask & (1 << lane)]
                wire.shuffle(items)
                lanes[lane].extend((t+i, msg) for i, msg in enumerate(items))
            lanes[wire.randrange(2)].append((t+wire.randint(6, 12), late))
        if family == "snapshot" and start >= CUTOVER and (
                start in (CUTOVER, CUTOVER+ORDERS) or wire.randrange(6) == 0):
            lanes[wire.randrange(2)].append((t+15, messages[wire.randrange(CUTOVER)]))
    return lanes


def _case(family, seed, varied=False):
    if family not in FAMILIES:
        raise ValueError(family)
    key = f"T12-depth5/{family}/{varied}/{seed}"
    rng = Random(key + "/messages")
    recovery = family == "snapshot"
    messages = _generation(rng, 0, CUTOVER if recovery else INCREMENTS,
                           hot=family == "hot_symbol", varied=varied)
    if recovery:
        messages.extend(_generation(rng, 1, INCREMENTS-CUTOVER, varied=varied))
    lanes = _transport(messages, family, Random(key + "/wire"), varied)
    return dict(family=family, seed=seed, lanes=lanes)


def make_case(family, seed):
    return _case(family, seed)


def stress_case(profile, seed):
    family = STRESS[profile]
    if profile == "random_recovery":
        return _case(family, seed, varied=True)
    # Maximum accumulation followed by contiguous full-rate order updates.
    messages = [(0, i, ADD, i, 0, 7, 0, 7, 31) for i in range(ORDERS)]
    for i in range(INCREMENTS - ORDERS):
        messages.append((0, len(messages), TRADE if i % 2 else CANCEL,
                         i // 24, 0, 7, 0, 7, 1))
    return dict(family=family, seed=0, lanes=_transport(messages, family, None))


def _pack(message):
    value = 0
    for width,field in zip(_WIDTHS,message,strict=True):
        value = (value << width) | field
    return value


def drive(case):
    data = []
    for name,items in zip(("a","b"),case["lanes"],strict=True):
        data.extend(f"    {name}[{n}]=57'h{(time<<42)|_pack(packet):x};"
                    for n,(time,packet) in enumerate(items))
    na,nb = map(len,case["lanes"])
    return f"""
module tb;
  reg clk,rst,out_ready;
  reg [1:0] in_valid,last;
  reg [56:0] a[0:{na-1}],b[0:{nb-1}];
  reg [41:0] msg_a,msg_b;
  wire [1:0] in_ready;
  wire publish,out_gen,done;
  wire [9:0] out_seq;
  wire [2:0] out_symbol;
  wire [79:0] bids,asks;
  integer n,i,j,stop_at;
  reg [1:0] take;
  dual_depth_book dut(.*);
  initial begin
    clk=0;rst=1;i=0;j=0;stop_at={LIMIT};in_valid=0;last=0;out_ready=0;msg_a=0;msg_b=0;
{chr(10).join(data)}
    repeat(3) begin #5 clk=1; #5 clk=0; end
    rst=0;
    for(n=0;n<stop_at;n=n+1) begin
      in_valid[0]=i<{na} && n>=a[i][56:42];
      in_valid[1]=j<{nb} && n>=b[j][56:42];
      last[0]=in_valid[0] && i=={na-1};
      last[1]=in_valid[1] && j=={nb-1};
      msg_a=in_valid[0]?a[i][41:0]:0;
      msg_b=in_valid[1]?b[j][41:0]:0;
      out_ready=n%13!=8;
      #5;
      take=in_valid & in_ready;
      if(publish) $display("D %0d %h %b %b %h",n,take,done,publish,
          {{out_gen,out_seq,out_symbol,bids,asks}});
      else $display("D %0d %h %b %b 0",n,take,done,publish);
      if(done && stop_at=={LIMIT}) stop_at=n+1+{GUARD};
      clk=1; #5 clk=0;
      if(take[0]) i=i+1;
      if(take[1]) j=j+1;
    end
    $finish(0);
  end
endmodule
"""


def observe(stdout):
    events = []
    for n,line in enumerate(stdout.splitlines()):
        m = re.fullmatch(r"D (\d+) ([0-3]) ([01]) ([01]) ([0-9a-fA-F]{1,44})",line)
        if not m or int(m[1])!=n or n>=LIMIT+GUARD:
            raise ValueError(f"T12 invalid observation at {n}")
        value = int(m[5],16)
        if value >= 1 << 174 or (m[4] == "0" and value):
            raise ValueError(f"T12 invalid publication at {n}")
        mask = (1<<80)-1
        publication = (value>>173,(value>>163)&1023,(value>>160)&7,
                       (value>>80)&mask,value&mask) if m[4]=="1" else None
        events.append((int(m[2]),int(m[3]),publication))
    return events


def _source(case):
    unique, arrivals = {}, {}
    for lane in case["lanes"]:
        for release, msg in lane:
            key = msg[:2]
            if unique.setdefault(key, msg) != msg:
                raise ValueError("inconsistent redundant feed")
            arrivals[key] = min(release, arrivals.get(key, release))
    return unique, arrivals


def reference(case):
    """Rebuild levels from the live orders on every publication."""
    unique, _ = _source(case)
    orders, result = {}, {}

    def depth(sym, side):
        levels = Counter()
        for symbol, direction, price, qty in orders.values():
            if (symbol, direction) == (sym, side):
                levels[price] += qty
        prices = sorted(levels, reverse=side == 0)[:5]
        return sum(((price << 13) | levels[price]) << (16*i) for i, price in enumerate(prices))

    for key in sorted(unique):
        gen, seq, op, oid, new, sym, side, price, qty = unique[key]
        if op == RESET:
            orders.clear()
            continue
        if op in (TRADE, CANCEL, DELETE, REPLACE):
            symbol, old_side, old_price, remaining = orders.pop(oid)
            if (sym, side) != (symbol, old_side):
                raise ValueError("invalid source update")
            if op in (CANCEL, TRADE):
                if not 1 <= qty <= remaining:
                    raise ValueError("invalid source reduction")
                if qty < remaining:
                    orders[oid] = (sym, side, old_price, remaining-qty)
        if op in (ADD, REPLACE, LOAD):
            which = new if op == REPLACE else oid
            if which in orders or not (1 <= price <= 7 and 1 <= qty <= 31):
                raise ValueError("invalid source order")
            orders[which] = (sym, side, price, qty)
        if op != LOAD:
            result[key] = (gen, seq, sym, depth(sym, 0), depth(sym, 1))
    if len(result) != INCREMENTS:
        raise ValueError("incorrect source workload")
    return result


def activity_window(events):
    return 0,len(events)-GUARD


def account_work(events):
    return sum(pub is not None and n%13!=8 for n,(_,_,pub) in enumerate(events))


def _p99(values):
    return sorted(values)[(99*len(values)-1)//100] if values else None


def check(case,events):
    expected = list(reference(case).values())
    unique,arrivals = _source(case)
    released, latest = {},0
    for key in sorted(unique):
        latest = max(latest,arrivals[key])
        released[key] = latest
    accepted,prefix = [0,0],[0,0]
    seen = set()
    latency,regular,repairs = [],[],[]
    held = None
    dual = cursor = 0
    lanes = case["lanes"]

    def fail(detail,status="BEHAVIOR_FAIL"):
        return dict(status=status,detail=f"cycle {cycle}: {detail}",cycles=cycle+1,work=0)

    for cycle,(take,done,pub) in enumerate(events[:LIMIT]):
        if done:
            if take or pub is not None or cursor!=len(expected) or accepted!=list(map(len,lanes)):
                return fail("early completion or missed capture")
            if events[cycle+1:] != [(0,0,None)]*GUARD:
                return fail("post-drain activity or missing guard")
            if not dual:
                return fail("no simultaneous two-feed capture","MECHANISM_FAIL")
            if (_p99(latency)>128 or max(latency)>192 or (_p99(regular) or 0)>128
                    or max(repairs,default=0)>96):
                return fail("latency or catch-up deadline","QOS_FAIL")
            return dict(status="PASS",detail="",cycles=cycle+1,work=account_work(events),
                        dual_captures=dual,duplicates=sum(accepted)-len(seen),
                        p99=_p99(latency),p99_no_gap=_p99(regular),worst=max(latency),
                        gap_events=len(repairs),max_catch_up=max(repairs,default=0))
        dual += int(take==3)
        for lane in (0,1):
            valid = accepted[lane]<len(lanes[lane])
            if valid:
                arrival,packet = lanes[lane][accepted[lane]]
                if cycle-arrival>32:
                    return fail(f"feed {lane} capture timeout","QOS_FAIL")
            if take & (1<<lane):
                if not valid or cycle<arrival:
                    return fail("phantom input capture")
                gen,seq = packet[:2]
                seen.add((gen,seq))
                accepted[lane] += 1
                while (gen,prefix[gen]) in seen:
                    prefix[gen] += 1
        if held is not None and pub!=held:
            return fail("publication changed during a stall")
        if pub is not None:
            if cursor>=len(expected):
                return fail("extra publication")
            gen,seq = expected[cursor][:2]
            if prefix[gen]<=seq:
                return fail(f"published before prefix {gen}/{seq}")
            if tuple(pub)!=expected[cursor]:
                return fail(f"wrong generation, sequence or depth at {gen}/{seq}")
            held = pub if cycle%13==8 else None
            if held is None:
                age = cycle-arrivals[gen,seq]
                latency.append(age)
                if arrivals[gen,seq]<released[gen,seq]:
                    repairs.append(cycle-released[gen,seq])
                else:
                    regular.append(age)
                cursor += 1
    return dict(status="QOS_FAIL",detail="missing completion",cycles=len(events),work=0)
