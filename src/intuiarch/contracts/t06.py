"""Concurrent placement, out-of-place mapping journal and interrupted GC."""
from . import _nand as nand

TOP, FAMILIES, WORK_UNIT = nand.TOP, nand.FAMILIES, nand.WORK_UNIT
LIMIT = 80000
SPEC = """T06 Model. Implement a flash translation layer with concurrent host
requests, persistent versioned checkpoints, garbage collection and recovery.
module ftl_ctrl(
 input clk, rst, input [3:0] req_valid, input [255:0] requests,
 input last, rsp_ready, output complete, output [1:0] tag, output [31:0] result,
 input [3:0] busy, input read_valid, input [63:0] read_data,
 output [2:0] cmd, output [12:0] addr, output [63:0] page
);
All sampling on rising edges. On synchronous high reset all volatile state
is lost. NAND alone persists. 4 independent dies x 64 blocks x 32 pages.
Address {die[1:0],block[5:0],slot[4:0]}. At most one command per edge,
only on an idle die. cmd=0 idle, 1 read (pipelined, response next edge),
2 prepare (program page into a blank location), 3 erase block (ignore
slot), 4 commit (set bit 63 of a previously prepared page at addr).
Changes persist on issue. Prepare, erase, commit leave that die busy for
2, 5, 1 further edges respectively. Reads do not make a die busy.

Blank page=0. Each committed page acts as its own mapping checkpoint.
page input to NAND on prepare must equal the intended committed word
{1'b1,trim,placement[1:0],logical_page[9:0],version[17:0],data[31:0]}.
NAND stores it with bit 63 cleared until commit. Use die=placement.
After a cut orphan prepares remain nonblank and must never be committed.
Highest COMMITTED version for each LPN is authoritative. Copies must agree.
Each die starts with 62 full and two blank blocks, shuffled stale pages
(version 1), and one live page per LPN across the array (version 2).
Every initial full block includes live data. Discover pages via reads.

Up to four requests in a group, distinct LPNs, any order. Each set bit
req_valid[i] offers requests[64*i +:64]={op[1:0],lpn[9:0],hint[1:0],
generation[17:0],payload[31:0]}. Held until acknowledged by a complete
pulse with tag=i, on rsp_ready and cmd=0 with all dies idle. Next group
starts the cycle after the last completion. op=0 READ issues a NAND read
of the current page in this group since reset, receives its data by
completion and returns low 32 bits on result (zero for TRIM).
1 WRITE and 2 TRIM commit a page with placement=hint, version=generation,
trim=(op==2), data=payload (zero for TRIM) before completion. Generations
increase globally from 3 in host order. 3 FLUSH, always alone, confirms
all prior changes durable. Remain idle after completing last=1 FLUSH.
GC may copy a current page read since reset. At commit the copy must
still be current. Never erase a sole current copy, even a tombstone.
While a host update is pending never prepare that version twice, or
relocate its committed page before acknowledging it. Leave no active
uncommitted prepare at finish. Orphans from earlier resets are allowed.
Prepare the first copies of two distinct host changes on different dies
while the first die is still busy, at least once per trace. At least one
live relocation to another block followed by reclaiming the source block
while the relocated version remains current is required.

Reboot family cuts power just after each of these four first occurrences:
host prepare with generation>=40, host commit with generation>=80,
GC copy commit, block erase. One reset edge clears busy and read response.
The same outstanding tags are presented again. A durable write may be
acknowledged only after re-reading its committed page. Uncommitted
changes must be redone. No rollback. Maintain >=8 blanks/die always,
>=64 each at finish, <=2 prepares per WRITE+TRIM averaged over the test.
Every group takes <=10000 active edges from start or latest restart,
finish within 80000 total edges including cuts. Credit stalls last one
cycle out of seven. Count 4 bytes per READ/WRITE. Workloads cover hot/cold
separation, overwrites with trims, sustained free-space pressure and cuts.
"""


def make_case(family, seed):
    case = nand.make_case(family, seed)
    groups, group = [], []
    requests = case.pop("requests")
    # Even a degenerate random hint pattern must permit cross-die concurrency.
    # Initial read, trim, read-after-trim then four disjoint updates.
    for i in range(4):
        op, _, _, gen, value = requests[i+3]
        requests[i+3] = (op, i, i, gen, value)
    requests[7] = (0, 3, 0, requests[7][3], 0)
    for r in requests:
        if group and (len(group) == 4 or r[0] == 3 or any(x[1] == r[1] for x in group)):
            groups.append(group)
            group = []
        if r[0] == 3:
            groups.append([r])
        else:
            group.append(r)
    assert not group
    return dict(case, groups=groups)


def _word(r):
    op, lpn, hint, gen, payload = r
    return op << 62 | lpn << 52 | hint << 50 | gen << 32 | payload


def _target(r):
    op, lpn, hint, gen, payload = r
    return nand._page(lpn, gen, hint, payload, op == 2)


def drive(case):
    count = len(case["groups"])
    init = [f"    mem[{i}]=64'h{x:x};" for i, x in enumerate(case["image"])]
    for i, g in enumerate(case["groups"]):
        word = sum(_word(r) << (64*j) for j, r in enumerate(g))
        init.append(f"    host[{i}]=256'h{word:x}; masks[{i}]={2**len(g)-1};")
    return f"""module tb;
 reg clk=0,rst=1,last=0,rsp_ready=0,read_valid=0;
 reg [3:0] req_valid=0,busy=0;
 reg [255:0] requests=0;
 reg [63:0] read_data=0;
 wire complete;
 wire [1:0] tag;
 wire [31:0] result;
 wire [2:0] cmd;
 wire [12:0] addr;
 wire [63:0] page;
 ftl_ctrl dut(.*);
 always #5 clk=~clk;
 reg [63:0] mem[0:8191], rd, word;
 reg [255:0] host[0:{count-1}];
 reg [3:0] masks[0:{count-1}], mask, cut;
 integer c,k,i,stop_at,until_at[0:3];
 reg reboot,rd_valid,update;
 initial begin
""" + "\n".join(init) + f"""
   repeat(3) @(negedge clk);
   i=0; cut=0; mask=masks[0]; reboot=0; rd_valid=0; stop_at={LIMIT};
   for(k=0;k<4;k=k+1) until_at[k]=0;
   for(c=0;c<stop_at;c=c+1) begin
     rst=reboot; reboot=0; req_valid=rst?0:mask;
     requests=i<{count}?host[i]:0; last=i=={count-1}; rsp_ready=!rst && c%7!=0;
     read_valid=!rst && rd_valid; read_data=read_valid?rd:0;
     for(k=0;k<4;k=k+1) busy[k]=!rst && until_at[k]>c;
     @(posedge clk);
     rd_valid=0;
     if(rst) begin
       $display("X");
       for(k=0;k<4;k=k+1) until_at[k]=0;
     end else begin
       $display("F %h %h %h %h %h %h %h %h",cmd,
         cmd==3?{{addr[12:5],5'b0}}:cmd==0?13'b0:addr,cmd==2?page:64'b0,
         read_valid,read_data,complete,complete?tag:2'b0,
         complete && requests[64*tag+62 +:2]==0?result:32'b0);
       word=(cmd==2)?page:mem[addr]; update=0;
       for(k=0;k<4;k=k+1) if(mask[k] && requests[64*k+32 +:18]==word[49:32]) update=1;
       if(cmd==1) begin rd=mem[addr]; rd_valid=1; end
       if(cmd==2) begin mem[addr]={{1'b0,page[62:0]}}; until_at[addr[12:11]]=c+3; end
       if(cmd==3) begin
         for(k=0;k<32;k=k+1) mem[{{addr[12:5],5'b0}}+k]=0;
         until_at[addr[12:11]]=c+6;
       end
       if(cmd==4) begin mem[addr][63]=1; until_at[addr[12:11]]=c+2; end
       if({int(case['family']=='reboot')}) begin
         if(!cut[0] && cmd==2 && update && word[49:32]>=40) begin cut[0]=1; reboot=1; end
         if(!cut[1] && cmd==4 && update && word[49:32]>=80) begin cut[1]=1; reboot=1; end
         if(!cut[2] && cmd==4 && !update) begin cut[2]=1; reboot=1; end
         if(!cut[3] && cmd==3) begin cut[3]=1; reboot=1; end
       end
       if(complete && i<{count}) begin
         mask[tag]=0;
         if(!mask) begin
           i=i+1;
           if(i=={count}) stop_at=c+5; else mask=masks[i];
         end
       end
     end
     @(negedge clk);
   end
   $finish(0);
 end
endmodule
"""


def observe(stdout):
    events = []
    for line in stdout.splitlines():
        if line == "X":
            events.append(None)
            continue
        fields = line.split()
        if len(fields) != 9 or fields[0] != "F":
            raise ValueError("invalid FTL event")
        events.append(tuple(int(x, 16) for x in fields[1:]))
    return events


def account_work(case):
    return sum(4 for g in case["groups"] for r in g if r[0] in (0, 1))


def activity_window(events):
    return 0, len(events)-4


def check(case, events):
    mem = case["image"].copy()
    latest, locations = {}, {}
    for a, w in enumerate(mem):
        if nand._version(w) == 2:
            latest[nand._lpn(w)] = w
            locations[nand._lpn(w)] = {a}
    groups = case["groups"]
    writes = sum(r[0] in (1, 2) for g in groups for r in g)
    pending = dict(enumerate(groups[0]))
    ready, blanks = [0]*4, [64]*4
    known, reads, cuts = set(), set(), set()
    copies, prepared, host_busy = {}, {}, {}
    group_prepares = set()
    response = None
    reboot = overlap = False
    index = start = programs = erases = relocations = reclaimed = worst = 0

    def fail(reason, status="BEHAVIOR_FAIL"):
        return dict(status=status, detail=f"cycle {c}: {reason}", work=0, cycles=c+1)

    for c, event in enumerate(events[:LIMIT]):
        if reboot != (event is None):
            return fail("reset schedule mismatch", "INFRA_ERROR")
        if reboot:
            ready = [0]*4
            start = c+1
            for table in (prepared, known, reads, host_busy, group_prepares):
                table.clear()
            reboot, response = False, None
            continue
        cmd, addr, page, valid, data, complete, tag, result = event
        if c-start >= 10000:
            return fail("recovery/group deadline", "QOS_FAIL")
        if valid != (response is not None) or valid and data != response:
            return fail("NAND peer mismatch", "INFRA_ERROR")
        if valid:
            known.add(data)
            reads.add(data)
        response = fault = None
        die = addr >> 11
        if cmd not in range(5) or cmd and (die not in range(4) or ready[die] > c):
            return fail("illegal command or busy die")
        if cmd == 1:
            response = mem[addr]
        if cmd == 2:
            if mem[addr] or page >> 63 != 1 or (page >> 60 & 3) != die:
                return fail("nonblank or illegal placement")
            key = nand._lpn(page)
            host = any(r[0] in (1, 2) and page == _target(r) for r in pending.values())
            if host:
                if latest[key] == page or page in group_prepares:
                    return fail("duplicate host prepare")
                group_prepares.add(page)
                overlap |= any(end > c for end in host_busy.values())
                host_busy[die] = c+3
                if nand._version(page) >= 40:
                    fault = "prepare"
            elif page not in known or latest[key] != page:
                return fail("unread or stale GC copy")
            mem[addr] = page ^ (1 << 63)
            prepared[addr] = page, host
            programs += 1
            blanks[die] -= 1
            ready[die] = c+3
            if blanks[die] < 8 or programs > 2*writes:
                return fail("free reserve or write amplification", "QOS_FAIL")
        if cmd == 4:
            if addr not in prepared:
                return fail("commit without current prepare")
            word, host = prepared.pop(addr)
            key = nand._lpn(word)
            if host:
                latest[key] = word
                locations[key].clear()
                reads.add(word)
                if nand._version(word) >= 80:
                    fault = "commit"
            elif latest[key] != word:
                return fail("stale relocation at commit")
            else:
                relocations += 1
                copies[addr] = (word, {a//32 for a in locations[key]})
                fault = "relocation"
            locations[key].add(addr)
            mem[addr] = word
            ready[die] = c+2
        if cmd == 3:
            block = set(range(addr & ~31, (addr & ~31)+32))
            for key in {nand._lpn(mem[a]) for a in block if mem[a]}:
                if locations[key] <= block:
                    return fail("erase of only durable copy")
                locations[key] -= block
            for a in block:
                blanks[die] += bool(mem[a])
                prepared.pop(a, None)
                copies.pop(a, None)
                mem[a] = 0
            reclaimed += any(addr//32 in sources and latest[nand._lpn(w)] == w
                             for w, sources in copies.values())
            erases += 1
            ready[die] = c+6
            fault = "erase"
        if case["family"] == "reboot" and fault and fault not in cuts:
            cuts.add(fault)
            reboot = True
        if complete:
            if cmd or max(ready) > c or c % 7 == 0 or tag not in pending:
                return fail("invalid completion, credit or busy die")
            r = pending.pop(tag)
            word = latest[r[1]]
            if r[0] == 0 and (word not in reads or result != word & 0xffffffff):
                return fail("wrong or unobserved read")
            if r[0] in (1, 2) and (word != _target(r) or word not in reads):
                return fail("unverified or non-durable update")
            if not pending:
                index += 1
                worst = max(worst, c-start+1)
                if index == len(groups):
                    if events[c+1:] != [(0,)*8]*4:
                        return fail("missing quiet drain")
                    if not overlap or not reclaimed:
                        return fail("missing concurrent host programs or live GC", "MECHANISM_FAIL")
                    if min(blanks) < 64 or prepared:
                        return fail("reclamation or journal debt", "QOS_FAIL")
                    return dict(status="PASS", detail="", work=account_work(case), cycles=c+1,
                                programs=programs, erases=erases, live_reclaims=reclaimed,
                                relocations=relocations, write_amplification=programs/writes,
                                free=blanks, cuts=sorted(cuts), worst_group=worst)
                pending = dict(enumerate(groups[index]))
                start = c+1
                reads.clear()
                group_prepares.clear()
    return dict(status="QOS_FAIL", detail="missing final FLUSH", work=0, cycles=len(events))
