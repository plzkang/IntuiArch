"""ROM, tagged read peer and transcript checks shared by the T02–04 contracts."""
import re
from typing import NamedTuple


class Tick(NamedTuple):
    read: tuple | None = None  # (tag, address)
    response: int | None = None
    event: int | None = None
    done: bool = False


TAIL = 3


def interface(top, config_bits, memory_bits, event_bits, limit):
    return f"""Supply synthesizable SystemVerilog with two or more connected modules.
module {top}(
 input clk, rst, output [15:0] cfg_addr, input [{config_bits-1}:0] cfg_data,
 input ready, output read_valid, output [5:0] tag, output [15:0] addr,
 input resp_valid, input [5:0] resp_tag, input [{memory_bits-1}:0] resp_data,
 output event_valid, output [{event_bits-1}:0] event_data, output done
);
Synchronous high reset for three rising edges. Count active edges from 0.
cfg_data is a combinational ROM indexed by cfg_addr. All other transfers occur on
rising edges. Issue one read on read_valid && ready. Offers while stalled are
ignored. Use a free tag. At most one response per edge, consumed without stalls,
possibly reordered, 2..32 edges plus queuing. A tag and its data are usable on
the edge AFTER its response. At most one event per edge, accepted immediately.
All enables and active payloads must be known. Pulse done alone after draining
all responses and events by edge {limit-1}, then stay idle. Unused bits in
event_data must be zero. Field offsets below count from the least significant bit.
"""


def drive(case, top, config_bits, memory_bits, event_bits):
    rom = "\n".join(f"      {k}: cfg_data={config_bits}'h{v:x};" for k, v in case["rom"].items())
    memory = "\n".join(f"    mem[{k}]={memory_bits}'h{v:x}; latency[{k}]={case['delay'][k]};"
                       for k, v in case["mem"].items())
    return f"""module tb;
  reg clk, rst, ready, resp_valid;
  wire [15:0] cfg_addr, addr;
  reg [{config_bits-1}:0] cfg_data;
  reg [5:0] resp_tag;
  reg [{memory_bits-1}:0] resp_data;
  wire read_valid, event_valid, done;
  wire [5:0] tag;
  wire [{event_bits-1}:0] event_data;
  reg [{memory_bits-1}:0] mem [0:{max(case['mem'])}], payload [0:63];
  integer latency [0:{max(case['mem'])}], due [0:63];
  integer c, i, last;
  {top} dut(.*);
  always @* begin
    case (cfg_addr)
{rom}
      default: cfg_data=0;
    endcase
  end
  initial begin
    clk=0; rst=1; ready=0; resp_valid=0; resp_tag=0; resp_data=0;
    for(i=0;i<64;i=i+1) due[i]=0;
{memory}
    repeat (3) begin #5 clk=1; #5 clk=0; end
    rst=0; last={case['limit']-1};
    for(c=0;c<=last;c=c+1) begin
      ready=(c%7!=2 && c%11!=5);
      resp_valid=0; resp_tag=0; resp_data=0;
      for (i=0;i<64;i=i+1)
        if (due[i]!=0 && due[i]<=c) begin
          resp_valid=1; resp_tag=i; resp_data=payload[i];
        end
      #5;
      $display("B %0d %h %h %h %h %h %h %h %h", c, read_valid,
          (read_valid && ready) ? tag : 6'b0, (read_valid && ready) ? addr : 16'b0,
          resp_valid, resp_tag, event_valid, event_valid ? event_data : {event_bits}'b0, done);
      if (resp_valid) due[resp_tag]=0;
      if (read_valid && ready) begin
        due[tag]=c+latency[addr];
        payload[tag]=mem[addr];
      end
      if (done && last=={case['limit']-1}) last=c+{TAIL};
      clk=1; #5 clk=0;
    end
    $display("END");
    $finish(0);
  end
endmodule
"""


def ready(c):
    return c % 7 != 2 and c % 11 != 5


def observe(stdout):
    ticks = []
    lines = stdout.splitlines()
    if not lines or lines[-1] != "END":
        raise ValueError("truncated bus transcript")
    for c, line in enumerate(lines[:-1]):
        fields = line.split()
        if (len(fields) != 10 or fields[:2] != ["B", str(c)]
                or any(not re.fullmatch("[0-9a-fA-F]+", v) for v in fields[2:])):
            raise ValueError(f"cycle {c}: malformed or unknown output {line[:200]}")
        rd, tag, addr, rv, rt, ev, data, done = (int(v, 16) for v in fields[2:])
        if max(rd, rv, ev, done) > 1 or max(tag, rt) > 63 or addr > 65535:
            raise ValueError(f"cycle {c}: invalid field")
        ticks.append(Tick((tag, addr) if rd and ready(c) else None,
                          rt if rv else None, data if ev else None, bool(done)))
    return ticks


class Violation(ValueError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def require(valid, message, status="BEHAVIOR_FAIL"):
    if not valid:
        raise Violation(message, status)


class Peer:
    """Reconstruct the deterministic peer independently from the SV transcript."""
    def __init__(self, case):
        self.pending = {}
        self.delay = case["delay"]

    def advance(self, c, read):
        if read is not None:
            tag, addr = read
            require(ready(c), "read on stalled cycle")
            require(0 <= tag < 64 and tag not in self.pending, "tag reused before response")
            require(addr in self.delay, f"unmapped read {addr}")
            self.pending[tag] = (c + self.delay[addr], addr)
        eligible = [t for t, (due, _) in self.pending.items() if due <= c]
        if eligible:
            tag = max(eligible)
            return tag, self.pending.pop(tag)[1]
        return None


def activity_window(events):
    return 0, len(events) - TAIL


def check_bus(case, events, oracle, account_work):
    peer = Peer(case)
    c = reads = 0
    try:
        for c, tick in enumerate(events):
            require(c < case["limit"], "deadline", "QOS_FAIL")
            response = peer.advance(c, tick.read)
            require(tick.response == (response[0] if response else None),
                    "memory peer disagreement", "INFRA_ERROR")
            if tick.done:
                require(not peer.pending and tick == Tick(done=True), "done before drain")
                require(events[c+1:] == [Tick()]*TAIL, "missing or active post-done guard")
                stats = oracle.finish(c)
                return dict(status="PASS", detail="", cycles=c+1, reads=reads,
                            work=account_work(events), **stats)
            reads += tick.read is not None
            oracle.step(c, tick.read, tick.event)
            if response:
                oracle.arrive(c, *response)
        raise Violation("no done before deadline", "QOS_FAIL")
    except Violation as exc:
        return dict(status=exc.status, detail=f"cycle {c}: {exc}", cycles=c+1, reads=reads, work=0)
