"""RV64 execution, speculative reads, store forwarding and precise recovery."""
from random import Random
import re

from ._rv64 import _branch, _imm, _store, _alu, _signed, _ECALL, _EBREAK
from .t02_04_bus import require, Violation

TOP = "rv64"
FAMILIES = ("redirect", "chase", "overlap", "trap")
WORK_UNIT = "program iterations"
_LIMIT, _QUIET = 12000, 3
_MASK = (1 << 64) - 1
SPEC = """T01. Build a two-issue two-retire RV64 core as connected synthesizable modules.
module rv64(
 input clk, rst, output [9:0] pc, input [31:0] insn0, insn1, output [1:0] accept,
 output read_valid, output [9:0] read_pc, output [7:0] read_addr, output [2:0] read_id,
 input resp_valid, input [2:0] resp_id, input [63:0] resp_data,
 output write_valid, output [7:0] write_addr, write_mask, output [63:0] write_data,
 output [1:0] execute, output [9:0] ex_pc0, ex_pc1, output [7:0] ex_addr0, ex_addr1,
 output [63:0] ex_data0, ex_data1,
 output [1:0] retire, output [9:0] pc0, pc1, output [4:0] rd0, rd1,
 output [63:0] value0, value1, output trap0, trap1
);

Rising edges, three synchronous active-high reset edges. Reset all architectural
registers and PC to 0, clear pending work. Hardwire x0. Standard 32-bit RV64I
OP/OP-IMM (including W), LUI/AUIPC, loads and stores of all natural widths,
branches, JAL/JALR, FENCE, ECALL (trap to 896), EBREAK (halt after retirement).
No virtual memory. PC byte addresses modulo 1024, aligned to 4. Data is 256 B
little endian. Each active edge drives pc; combinational insn0 and insn1 at
pc and pc+4. accept=00,01,11 consumes zero, one or both words in order.
Each word can be consumed ONCE, then reads back as zero. Programs are acyclic.
Use the same lane masks for execute and retire, lane 0 first. Active fields
and controls must be known. No transactions after halt, drain all responses.
Limit 12000 edges. Work is eight unrolled algorithm iterations.

Each read_valid edge issues an aligned-down 64-bit read tagged by instruction
read_pc and a free read_id 0..7. Read before write. Responses may reorder,
one per edge, use immediately; reuse the ID only on a later edge. Supply one
matching returned read for every architectural load except the required
forward below. Discard late wrong-path data. Additional speculative reads
are legal at accepted load PCs. A store writes ONLY on retirement. Use
aligned-down write_addr, one write_mask bit per byte, shift write_data to
the addressed lanes and zero unused bytes. At most one visible write per edge.

Report execution via execute lanes, exactly once before or with retirement
for each architectural nonzero register write or store. No branch-only,
squashed or x0 execution reports. Use ex_pc, ex_addr (aligned memory address,
zero for ALU), ex_data (final register result or aligned store data). Inputs
must be produced by older executions by this edge. Report stores when buffered.
Retire every architectural instruction in order, report its PC, rd and result
(zero rd/value for non-writers or x0) and trap=1 only for ECALL. Report at
least one dual retirement. Ignore inactive fields.

Directed window in all programs, byte PCs:
* Consume PCs 0..124 in order (32 live words) before the PC 0 load returns.
Issue PC 0 first (96-edge latency). PC 4 depends on it. PCs 8..28 are six
independent loads with 40..45 edge delays. PCs 32/36 are independent ADDIs.
Dual-execute two independent ALU instructions, buffer all eight stores at
40..68, and forward into LD at 72 without any read for it, all BEFORE PC 0
returns. Forward only after executing the matching unretired store.
* Two pending conditional branches at 112 and 116 both depend on x1 from
PC 0. Predict through both. Speculatively issue the PC 120 LD (180-edge delay)
so all eight distinct reads overlap. Recover to PC 132 and execute its load
before the late response to PC 120. Squash all wrong-path writes and traps.
* PC 136 loads the address for SB at 140. Issue and receive LD at 144 while
that address is pending. The stale byte differs. Repair via replay or merging
the executing store before reporting the final LD value. Then run mixed
branch, pointer, partial store or long-latency trap workloads.
"""


def make_case(family, seed):
    if family not in FAMILIES:
        raise ValueError(family)
    rng = Random(f"RV64:data:{family}:{seed}")
    code = Random(f"RV64:program:{family}:{seed}")
    delays = Random(f"RV64:latency:{family}:{seed}")
    words = [rng.getrandbits(64) for _ in range(32)]
    latency = [96, *range(40, 46), 180, 3, 70] + [delays.randint(3, 13) for _ in range(22)]
    words[0] = rng.choice([0, rng.randrange(1, 1 << 64)])
    words[9] = 200 + rng.randrange(8)
    lane = 8*(words[9] % 8)
    words[25] = words[25] & ~(255 << lane) | ((words[8] ^ 255) & 255) << lane
    latency[25] = 4
    p = [_imm(1, 0, 0, 3), _imm(2, 1, -5)]
    p.extend(_imm(i+2, 0, i*8, 3) for i in range(1, 7))
    p.extend(_imm(i, 0, code.randrange(-2048, 2048)) for i in (9, 10))
    p.extend(_store(0, 9+i%2, 128+8*i) for i in range(8))
    p.append(_imm(11, 0, 128, 3))
    p.extend(_imm(i, 0, code.randrange(-2048, 2048)) for i in range(12, 21))
    p.extend([_branch(1, 0, 20), _branch(1, 0, 16, True), _imm(12, 0, 56, 3),
              _store(0, 12, 216), _ECALL, _imm(12, 0, 64, 3), _imm(13, 0, 72, 3),
              _store(13, 12, 0, True), _imm(14, 0, 200, 3)])
    # Signed/unsigned and word ALU, sign-extending upper immediates and jumps.
    p.extend([0x80000ab7, 0x00001b17, 0x00800bef, _store(0, 2, 208)])
    for i in range(8):
        p.append(_alu(20, 2, 14) | i << 12)
        p.append(_imm(19, 20, code.randrange(32)) | i << 12)
        if i in (0, 1, 5):
            p.extend([_alu(18, 19, 3) | i << 12 | 8, _imm(17, 18, 7) | i << 12 | 8])
    p.extend([_alu(16, 3, 4) | 1 << 30, _alu(17, 5, 6) | 5 << 12 | 1 << 30,
              _imm(21, 0, len(p)*4+16), 0x67 | 21 << 15 | 22 << 7, 0x0f])
    if family == "chase":
        path = code.sample(range(10, 16), 6)
        for i, nxt in zip(path, path[1:]+path[:1]):
            words[i] = nxt*8
        p.append(_imm(23, 0, path[0]*8))
    for i in range(8):
        if family == "redirect":
            f = (0, 1, 4, 5, 6, 7, 0, 1)[i]
            p.extend([_imm(24, 0, 80+i, 4), _imm(25, 0, code.randrange(256)),
                      _branch(24, 25, 12) | f << 12, _store(0, 24, 224+i, True),
                      _imm(14, 14, -1), _branch(24, 25, 8, True), _alu(14, 14, 3, True)])
        elif family == "chase":
            p.extend([_imm(23, 23, 0, 3), _imm(24, 0, 192+8*(i%4), 3),
                      _imm(25, 23, 96, 3), _alu(26, 24, 25, True), _alu(14, 14, 26)])
        elif family == "overlap":
            f = i % 3
            offset = code.randrange(8 >> f) << f
            addr = 128+8*i
            p.extend([_store(0, 14, addr), _store(0, 3+i, addr+offset, True) | f << 12,
                      _imm(24, 0, addr+offset, f), _imm(25, 0, addr+offset, f+4),
                      _imm(26, 0, addr, 3), _alu(14, 24, 25, True), _alu(14, 14, 26)])
        else:
            latency[10+i] = 90
            p.extend([_imm(24, 0, 80+i*8, 3), _imm(25, 0, 160+(i%4)*8, 3),
                      _branch(24, 25, 8, True), _store(0, 3, 240), _alu(14, 14, 24)])
        p.append(_store(0, 14, 248))
    if family == "trap":
        p.extend([_ECALL, _store(0, 3, 248), _EBREAK])
        p.extend([_EBREAK]*(224-len(p)))
        p.extend([_alu(15, 14, 24, True), _store(0, 15, 248)])
    p.extend([_EBREAK]*(256-len(p)))
    return dict(family=family, seed=seed, program=p, words=words, latency=latency)


def _integer(op, f, insn, a, b):
    width = 32 if op & 8 else 64
    mask = (1 << width)-1
    x = a & mask
    y = (b if op & 32 else _signed(insn >> 20, 12)) & mask
    sh, alt = y % width, bool(insn & (1 << 30))
    if f == 0:
        val = x-y if op & 32 and alt else x+y
    elif f == 1:
        val = x << sh
    elif f == 2:
        val = int(_signed(x, width) < _signed(y, width))
    elif f == 3:
        val = int(x < y)
    elif f == 4:
        val = x ^ y
    elif f == 5:
        val = (_signed(x, width) if alt else x) >> sh
    elif f == 6:
        val = x | y
    else:
        val = x & y
    return _signed(val & mask, width)


def reference(case):
    """Decode the binary independently. Track the actual producer of each operand."""
    regs, producers = [0]*32, {}
    data = bytearray(b"".join(x.to_bytes(8, "little") for x in case["words"]))
    pc, result = 0, []
    for _ in range(256):
        i = case["program"][pc >> 2]
        op, f, rs, rt = i & 127, i >> 12 & 7, i >> 15 & 31, i >> 20 & 31
        a, b = regs[rs], regs[rt]
        val, next_pc, rd = 0, pc+4, i >> 7 & 31
        read = write = None
        uses = [rs]
        if op in (0x33, 0x3b, 0x63, 0x23):
            uses.append(rt)
        if op in (0x13, 0x1b, 0x33, 0x3b):
            val = _integer(op, f, i, a, b)
        elif op in (0x17, 0x37):
            val = _signed(i & ~4095, 32)+(pc if op == 0x17 else 0)
            uses = []
        elif op == 0x6f:
            off = (i >> 31 << 20 | (i & 0xff000) | (i >> 20 & 1) << 11 | (i >> 21 & 1023) << 1)
            val, next_pc, uses = pc+4, pc+_signed(off, 21), []
        elif op == 0x67:
            val, next_pc = pc+4, (a+_signed(i >> 20, 12)) & ~1
        elif op == 0x63:
            rd = 0
            off = (i >> 31 << 12 | (i >> 7 & 1) << 11 | (i >> 25 & 63) << 5 | (i >> 8 & 15) << 1)
            predicate = {0: a == b, 4: _signed(a, 64) < _signed(b, 64), 6: a < b}[f & 6]
            if predicate != bool(f & 1):
                next_pc = pc+_signed(off, 13)
        elif op in (3, 0x23):
            imm = i >> 20 if op == 3 else (i >> 25 << 5 | rd)
            addr = a+_signed(imm, 12)
            size = 1 << (f & 3)
            if not 0 <= addr <= 256-size or addr % size:
                raise ValueError("invalid reference address")
            if op == 3:
                read = addr & ~7
                val = int.from_bytes(data[addr:addr+size], "little", signed=f < 4)
            else:
                rd = 0
                raw = b.to_bytes(8, "little")[:size]
                data[addr:addr+size] = raw
                write = [addr & ~7, ((1 << size)-1) << (addr%8),
                         int.from_bytes(raw, "little") << (8*(addr%8))]
        elif i in (_ECALL, _EBREAK) or op == 15:
            rd, uses = 0, []
            if i == _ECALL:
                next_pc = 896
        else:
            raise ValueError(f"unknown binary {i:x}")
        deps = {producers[r] for r in uses if r in producers}
        if rd:
            producers[rd], regs[rd] = pc, val & _MASK
        result.append(dict(commit=[pc, rd, regs[rd], int(i == _ECALL)], read=read, write=write,
                           execute=[pc, write[0], write[2]] if write else
                           [pc, read or 0, regs[rd]] if rd else None, deps=deps))
        pc = next_pc % 1024
        if i == _EBREAK:
            return result
    raise ValueError("reference failed to halt")


def drive(case: dict) -> str:
    """Clocked memory peer. Sample offers just before the active edge."""
    init = []
    for name, width, data in (("rom", 32, case["program"]), ("mem", 64, case["words"]),
                              ("delay_cycles", 32, case["latency"])):
        init.extend(f"    {name}[{i}]={width}'h{v:x};" for i, v in enumerate(data))
    return """
module tb;
  reg [255:0] consumed;
  reg clk, rst, resp_valid;
  reg [2:0] resp_id;
  reg [63:0] resp_data;
  reg [31:0] rom [0:255];
  reg [63:0] mem [0:31], payload [0:7];
  integer delay_cycles [0:31], due [0:7];
  integer c, i, quiet, stopped, occupied;
  wire [9:0] pc, read_pc, pc0, pc1;
  wire [31:0] insn0 = consumed[pc[9:2]] ? 0 : rom[pc[9:2]];
  wire [31:0] insn1 = consumed[pc[9:2]+8'd1] ? 0 : rom[pc[9:2]+8'd1];
  wire read_valid, write_valid, trap0, trap1;
  wire [7:0] read_addr, write_addr, write_mask;
  wire [2:0] read_id;
  wire [63:0] write_data, value0, value1;
  wire [1:0] retire;
  wire [4:0] rd0, rd1;
  wire [1:0] accept, execute;
  wire [9:0] ex_pc0, ex_pc1;
  wire [7:0] ex_addr0, ex_addr1;
  wire [63:0] ex_data0, ex_data1;

  rv64 dut(.*);
  initial begin
    consumed=0; clk=0; rst=1; stopped=0; quiet=0;
    resp_valid=0; resp_id=0; resp_data=0;
    for (i=0;i<8;i=i+1) due[i]=0;
""" + "\n".join(init) + """
    repeat (3) begin #5 clk=1; #5 clk=0; end
    rst=0;
    for (c=1;c<=MAX_CYCLES;c=c+1) begin
      resp_valid=0; resp_id=0; resp_data=0;
      for (i=0;i<8;i=i+1)
        if (due[i]!=0 && due[i]<=c) begin
          resp_valid=1; resp_id=i; resp_data=payload[i];
        end
      #5;

      $display("T %0d %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h",
        c, pc, read_valid, read_valid ? read_pc : 10'b0,
        read_valid ? read_addr : 8'b0, read_valid ? read_id : 3'b0,
        resp_valid, resp_id, resp_data,
        write_valid, write_valid ? write_addr : 8'b0, write_valid ? write_mask : 8'b0,
        write_valid ? write_data : 64'b0, retire,
        retire[0] ? pc0 : 10'b0, retire[0] ? rd0 : 5'b0,
        retire[0] ? value0 : 64'b0, retire[0] ? trap0 : 1'b0,
        retire[1] ? pc1 : 10'b0, retire[1] ? rd1 : 5'b0,
        retire[1] ? value1 : 64'b0, retire[1] ? trap1 : 1'b0, accept, execute,
        execute[0] ? ex_pc0 : 10'b0, execute[0] ? ex_addr0 : 8'b0, execute[0] ? ex_data0 : 64'b0,
        execute[1] ? ex_pc1 : 10'b0, execute[1] ? ex_addr1 : 8'b0, execute[1] ? ex_data1 : 64'b0);
      if(accept[0]) consumed[pc[9:2]]<=1;
      if(accept[1]) consumed[pc[9:2]+8'd1]<=1;
      if (resp_valid) due[resp_id]=0;
      if (read_valid) begin
        due[read_id]=c+delay_cycles[read_addr[7:3]];
        payload[read_id]=mem[read_addr[7:3]];
      end
      if (write_valid)
        for (i=0;i<8;i=i+1)
          if (write_mask[i]) mem[write_addr[7:3]][8*i+:8]=write_data[8*i+:8];
      occupied=0;
      for (i=0;i<8;i=i+1) if (due[i]!=0) occupied=1;
      if (stopped && !occupied && !resp_valid) quiet=quiet+1;
      if ((retire[0] && rom[pc0[9:2]]==32'h00100073) ||
          (retire[1] && rom[pc1[9:2]]==32'h00100073)) stopped=1;
      clk=1; #5 clk=0;
      if (quiet==QUIET_CYCLES) $finish(0);
    end
    $finish(0);
  end
endmodule
""".replace("MAX_CYCLES", str(_LIMIT + _QUIET)).replace("QUIET_CYCLES", str(_QUIET))


def observe(stdout: str) -> list:
    widths = [10, 1, 10, 8, 3, 1, 3, 64, 1, 8, 8, 64, 2] + [10, 5, 64, 1]*2 + [2, 2] + [10, 8, 64]*2
    events = []
    for n, line in enumerate(stdout.splitlines(), 1):
        fields = line.split()
        if len(fields) != len(widths) + 2 or fields[:2] != ["T", str(n)] or n > _LIMIT + _QUIET:
            raise ValueError(f"T01 malformed trace at line {n}")
        if not all(re.fullmatch(r"[0-9a-fA-F]{1,16}", v) for v in fields[2:]):
            raise ValueError(f"T01 unknown signal at cycle {n}: {line[:160]}")
        nums = [int(v, 16) for v in fields[2:]]
        if 2 in (nums[12], nums[21], nums[22]) or any(v >> w for v, w in zip(nums, widths, strict=True)):
            raise ValueError(f"T01 invalid transfer enables at cycle {n}")
        events.append({"cycle": n, "pc": nums[0],
                       "read": nums[2:5] if nums[1] else None,
                       "response": nums[6:8] if nums[5] else None,
                       "write": nums[9:12] if nums[8] else None,
                       "accept": nums[21],
                       "execute": [nums[23 + 3*j:26 + 3*j] for j in range(nums[22].bit_count())],
                       "commits": [nums[13 + 4*j:17 + 4*j] for j in range(nums[12].bit_count())]})
    if not events:
        raise ValueError("T01 empty trace")
    return events


def account_work(events):
    return sum(bool(e["write"] and e["write"][0] == 248 and
                    any(commit[0] < 896 for commit in e["commits"])) for e in events)


def activity_window(events):
    return 0, len(events)-_QUIET


def check(case, events):
    expected = reference(case)
    by_pc = {step["commit"][0]: step for step in expected}
    words = case["words"].copy()
    pending, returned, executed, accepted = {}, {}, {}, set()
    cycles = retired = 0
    prefix = set(range(0, 128, 4))
    buffered = set(range(40, 72, 4))
    eight_reads = {0, 8, 12, 16, 20, 24, 28, 120}
    evidence = dict(window32=False, pending_branches=False, eight_reads=False, eight_stores=False,
                    dual_alu=False, dual_retire=False, forward=False, recovery=False, alias=False)
    try:
        for n, e in enumerate(events, 1):
            request, commits = e["read"], e["commits"]
            require(n == e["cycle"] and e["pc"] % 4 == 0, "invalid cycle or PC")
            if retired == len(expected):
                require(not (request or commits or e["accept"] or e["execute"] or e["write"]),
                        "transaction after EBREAK")
                if not pending:
                    require(not e["response"], "unexpected response after drain")
                    continue
            cycles = n
            require(n <= _LIMIT, "timeout", "QOS_FAIL")
            for lane in range(e["accept"].bit_count()):
                pc = (e["pc"] + 4*lane) % 1024
                require(pc not in accepted, f"repeated fetch PC {pc}")
                if len(accepted) < 32:
                    require(pc == len(accepted)*4, "missing sequential window fill", "MECHANISM_FAIL")
                accepted.add(pc)

            if request:
                pc, addr, tag = request
                require(tag not in pending and pc in accepted and addr % 8 == 0
                        and (case["program"][pc//4] & 127) == 3, f"invalid read {request}")
                require(pc != 72, "missing forwarding", "MECHANISM_FAIL")
                if not pending and not returned:
                    require(pc == addr == 0, "first read must be PC 0")
                pending[tag] = n+case["latency"][addr//8], pc, addr, words[addr//8]
            awaiting = {(pc, a) for _, pc, a, _ in pending.values()}
            if len(awaiting) == 8 and all(
                    (p, 56 if p == 120 else by_pc[p]["read"]) in awaiting for p in eight_reads):
                evidence["eight_reads"] = True
            eligible = [tag for tag, (due, *_) in pending.items() if due <= n]
            if eligible:
                tag = max(eligible)
                _, pc, addr, value = pending.pop(tag)
                require(e["response"] == [tag, value], "memory peer mismatch", "INFRA_ERROR")
                returned.setdefault((pc, addr), n)
                if (pc, addr) == (144, 200) and (136, 72) in awaiting and (136, 72) not in returned:
                    evidence["alias"] = True
            else:
                require(not e["response"], "unexpected memory response", "INFRA_ERROR")
            for operation in e["execute"]:
                pc = operation[0]
                require(pc in by_pc and pc in accepted and pc not in executed,
                        f"duplicate or unaccepted execution {pc}")
                step = by_pc[pc]
                require(step["execute"] == operation, f"execution mismatch PC {pc}")
                require(step["deps"] <= executed.keys(), f"unavailable operands PC {pc}")
                if pc == 72:
                    require(40 in executed, "load before store buffer entry")
                    evidence["forward"] = (0, 0) not in returned
                elif step["read"] is not None:
                    require((pc, step["read"]) in returned, f"missing read response PC {pc}")
                if pc == 144:
                    require(140 in executed, "stale load before alias resolution")
                if pc == 132:
                    evidence["recovery"] = ((120, 56) in awaiting and (120, 56) not in returned
                                            and (0, 0) in returned)
                executed[pc] = n
            if (0, 0) in awaiting and (0, 0) not in returned:
                evidence["window32"] |= prefix <= accepted
                evidence["pending_branches"] |= {112, 116, 120} <= accepted and (120, 56) in awaiting
                evidence["eight_stores"] |= buffered <= executed.keys()
                if len(e["execute"]) == 2:
                    a, b = (item[0] for item in e["execute"])
                    if all(32 <= p <= 36 or 76 <= p <= 108 for p in (a, b)):
                        evidence["dual_alu"] = True

            evidence["dual_retire"] |= len(commits) == 2
            stores = []
            for commit in commits:
                pc = commit[0]
                require(retired < len(expected) and pc in accepted and
                        commit == expected[retired]["commit"], f"incorrect retirement {retired} PC {pc}")
                step = expected[retired]
                require(not step["execute"] or pc in executed, f"commit without execution PC {pc}")
                if step["write"]:
                    stores.append(step["write"])
                retired += 1
            require(stores == ([e["write"]] if e["write"] else []), "incorrect visible store")
            for addr, mask, data in stores:
                enabled = sum(255 << (8*j) for j in range(8) if mask >> j & 1)
                words[addr//8] = words[addr//8] & ~enabled | data
        require(retired == len(expected) and not pending, "missing retirement or drain")
        require(activity_window(events)[1] == cycles, "quiet guard", "INSUFFICIENT_EVIDENCE")
        require(account_work(events) == 8, "missing output iterations")
        missing = [name for name, passed in evidence.items() if not passed]
        require(not missing, "missing " + ", ".join(missing), "MECHANISM_FAIL")
    except Violation as err:
        return dict(status=err.status, detail=f"cycle {cycles}: {err}", work=0, cycles=cycles,
                    evidence=evidence)
    return dict(status="PASS", detail="", work=8, cycles=cycles, retired=retired,
                evidence=evidence, output_word=words[31])
