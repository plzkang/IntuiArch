"""HBM with independent throughput and latency passes and tenant service proofs."""
from . import _hbm as pins

TOP, FAMILIES, WORK_UNIT = pins.TOP, pins.FAMILIES, pins.WORK_UNIT
DATA_BITS = pins.DATA_BITS
SPEC = """T05 Model — multi-tenant HBM command controller. Implement synthesizable
SystemVerilog with at least two connected modules. Exact top ports:

module hbm_ctrl(
 input clk, input rst,
 input req_valid, input [5:0] req_id, input [1:0] req_tenant,
 input req_wr, input req_fence, input [11:0] req_addr, input [255:0] req_data,
 input credit,
 output [2:0] cmd, output [11:0] cmd_addr,
 output [5:0] cmd_id, output [255:0] cmd_data
);

All sampling is at rising edges. Synchronous active-high reset empties the queue
and closes all banks. Cycle 0 is the first edge with rst=0. Exactly 64 requests,
IDs 0..63 in order, arrive on req_valid, at most one per edge. Always capture
them (no ready). All 64 may be outstanding at once. Each has tenant 0..3,
address {pseudochannel[0],bank[2:0],row[4:0],column[2:0]} in 32-byte units,
write flag and 256-bit payload. A fence flag on an ordinary request requires
all older transfers before it and all younger transfers after it, globally.
Otherwise only identical-address transfers must preserve arrival order.

One shared command port, no command buffering. cmd_addr uses the request
layout. cmd encodings and required fields:
0 NOP. 1 ACT opens cmd_addr's row in a closed bank. 2 PRE closes an open bank.
3 RD or 4 WR completes one previously captured request on this very edge,
only with credit=1. Match its exact cmd_id, cmd_addr, operation and, for WR,
cmd_data. Its row must be open. Never issue on the request's arrival edge.
The external bridge uses the ID to deliver read data or acknowledge the write.
No PHY or payload return logic in the DUT. Memory starts zero. Credit may
stall either transfer type, including a stall during the first 64 arrivals.
5 REF refreshes a closed bank. PRE and REF use only cmd_addr[11:8].
6 DONE once after drain, then NOP forever. Unused fields are ignored.

Timing in edge differences: ACT to RD/WR >=2, ACT to PRE >=4, RD/WR to PRE
>=2, PRE to ACT/REF >=2, REF to ACT/REF >=3, all per bank. On each channel
allow at most four ACTs in any ten consecutive cycles and >=2 cycles between
ACTs. Changing RD/WR direction on a channel requires >=3 cycles between
transfers. Same-direction transfers may be consecutive. Demonstrate at
least two simultaneously open banks at some point in each trace.
Refresh every bank at least once by DONE. First REF by cycle 255, subsequent
gaps <=256, and at DONE no REF older than 256 cycles. At DONE all 64 transfers
must have completed, all banks closed and PRE/REF delay elapsed in every bank.
Each tenant's P99 arrival-to-transfer latency (nearest rank, edge difference)
must be <=1024 cycles and DONE by cycle 1199. Speed is 2048 bytes divided by
cycles from 0 through DONE inclusive. Test families are streaming, hot-bank
conflicts, mixed short reads and background writes, and bursts with long
credit stalls under refresh pressure. Example: ACT bank 0 row 0 at cycle 0,
RD of address 0 at 2 (if already queued and credited), PRE at 4, REF at 6.

Each test runs two independent 64-request traces, separated by three reset
edges. The scored throughput and activity window use only the first
(saturated, one arrival per cycle); the second uses fixed sparse arrivals
for tail latency. All hard checks apply to BOTH. Credit can be absent
through a refresh deadline. Refresh is independent of credit.
In each trace two distinct banks must both have transferred data and
still be open at the same time. Opening an unused row does not count.
At each actual RD/WR edge, a tenant is eligible if it has a captured
unserved request with no older unfinished fence, same-address predecessor,
or older unfinished request if itself fenced. Test this before retiring
the transfer. Exclude bank and bus timing from eligibility. No tenant
may be eligible and unserved at 12 consecutive transfer edges. Count
across PRE, REF and idle cycles. Serving it or being ineligible at a
transfer resets its counter. P99 is measured separately per tenant per pass.
"""


def make_case(family, seed):
    runs = [pins.trace(family, 2 * seed, sparse=False),
            pins.trace(family, 2 * seed + 1, sparse=True)]
    return dict(family=family, seed=seed, runs=runs)


def drive(case):
    # Reuse the pin-level bridge, including independent memory initialization.
    fast, tail = (pins.drive(run) for run in case["runs"])
    declaration = "    localparam"
    head = fast.split(declaration, 1)[0]
    grant = declaration + tail.split(declaration, 1)[1].split(";", 1)[0] + ";"
    declarations, first = fast[len(head):].split("initial begin", 1)
    second = tail.split("initial begin", 1)[1]
    return (head + grant.replace("grants", "tail_grants") + "\n" + declarations
            + "initial begin" + first.split("$finish;", 1)[0]
            + "rst=1; req_valid=0; credit=0;"
            + second.replace("grants", "tail_grants").replace("$finish;", "$finish(0);"))


def observe(stdout):
    parts = stdout.split("END\n")
    if len(parts) != 3 or parts[-1].strip():
        raise ValueError("expected two independent HBM traces")
    return [pins.observe(p + "END\n") for p in parts[:2]]


def activity_window(events):
    return pins.activity_window(events[0])


def account_work(events):
    return pins.account_work(events[0])


def _service(case, events):
    result = pins.check(case, events)
    if result["status"] != "PASS":
        return result
    pending = case["requests"].copy()
    active = set()
    gaps, longest = [0]*4, [0]*4
    peak = 0
    for c, (op, address, tag, _) in enumerate(events):
        if op == pins.PRE:
            active.discard(address >> 8)
        if op not in (pins.RD, pins.WR):
            continue
        active.add(address >> 8)
        peak = max(peak, len(active))
        eligible, seen = set(), set()
        for i, r in enumerate(pending):
            if r["arrival"] >= c or (i and r["fence"]):
                break
            if r["addr"] not in seen:
                eligible.add(r["tenant"])
            seen.add(r["addr"])
            if r["fence"]:
                break
        served = case["requests"][tag]
        pending.remove(served)
        for t in range(4):
            gaps[t] = gaps[t]+1 if t in eligible and served["tenant"] != t else 0
            longest[t] = max(longest[t], gaps[t])
            if gaps[t] >= 12:
                return dict(status="QOS_FAIL", detail=f"cycle {c}: tenant {t} bypassed 12 times",
                            cycles=c+1, work=0)
    if peak < 2:
        return dict(status="MECHANISM_FAIL", detail="no overlapping productive banks",
                    cycles=result["cycles"], work=0)
    return dict(result, max_bypass=longest, productive_banks=peak)


def check(case, events):
    if len(events) != 2:
        return dict(status="BEHAVIOR_FAIL", detail="two HBM passes required", cycles=0, work=0)
    runs = []
    for i, (trace, log) in enumerate(zip(case["runs"], events)):
        metrics = _service(trace, log)
        if metrics["status"] != "PASS":
            return dict(metrics, detail=f"pass {i+1}: {metrics['detail']}")
        runs.append(metrics)
    return dict(runs[0], latency_pass=runs[1])
