"""Single-lane streaming peer and strict event checks shared by T09 and T10."""
import re

GUARD = 4


def ready(cycle, burst):
    return cycle % 11 != 6 and (not burst or cycle % 53 < 35)


def drive(top, words, in_bits, count, out_bits, limit, burst):
    init = "\n".join(f"    words[{i}]={in_bits}'h{v:x};" for i, v in enumerate(words))
    return f"""
module tb;
  reg clk, rst, out_ready;
  integer c, sent, received, quiet;
  reg [{in_bits-1}:0] words [0:{len(words)-1}];
  wire in_valid = sent < {len(words)};
  wire [{in_bits-1}:0] in_data = in_valid ? words[sent] : 0;
  wire in_ready, out_valid;
  wire [{out_bits-1}:0] out_data;
  {top} dut(.*);
  initial begin
    clk=0; rst=1; sent=0; received=0; quiet=0; out_ready=0;
{init}
    repeat(3) begin #5 clk=1; #5 clk=0; end
    rst=0;
    for(c=0; c<{limit + GUARD}; c=c+1) begin
      out_ready=(c%11!=6) && ({int(not burst)} || c%53<35);
      #5;
      $display("S %0d %b %b %h",c,in_valid && in_ready,out_valid,out_valid?out_data:0);
      if(received=={count}) quiet=quiet+1;
      if(out_valid && out_ready) received=received+1;
      // Change the source only after sampling the receiving flip-flops.
      if(in_valid && in_ready) begin clk=1; #1 sent=sent+1; end
      else begin clk=1; #1; end
      #4 clk=0;
      if(quiet=={GUARD}) $finish(0);
    end
    $finish(0);
  end
endmodule
"""


def observe(stdout, bits, limit):
    events = []
    for cycle, line in enumerate(stdout.splitlines()):
        m = re.fullmatch(r"S (\d+) ([01]) ([01]) ([0-9a-fA-F]{1,16})", line)
        if not m or int(m[1]) != cycle or cycle >= limit + GUARD or int(m[4], 16) >> bits:
            raise ValueError(f"unknown or invalid stream signal at cycle {cycle}: {line[:96]}")
        events.append((int(m[2]), int(m[4], 16) if m[3] == "1" else None))
    if not events:
        raise ValueError("missing stream trace")
    return events


def check(events, inputs, expected, limit, burst, schedule, work):
    """schedule(cycle, accepted, emitted, valid) can impose per-task limits."""
    accepted = emitted = 0
    held = finish = first = None

    def result(status, detail, cycles):
        return dict(status=status, detail=detail, cycles=cycles, work=work if status == "PASS" else 0,
                    accepted=accepted, emitted=emitted, first_output=first)

    for cycle, (take, data) in enumerate(events):
        if take and accepted >= inputs:
            return result("BEHAVIOR_FAIL", "extra input", cycle + 1)
        if finish is not None and (take or data is not None):
            return result("BEHAVIOR_FAIL", "traffic after drain", cycle + 1)
        if held is not None and data != held:
            return result("BEHAVIOR_FAIL", f"output changed under stall at {cycle}", cycle + 1)
        accepted += take
        if data is not None:
            if emitted >= len(expected) or data != expected[emitted]:
                want = f"{expected[emitted]:x}" if emitted < len(expected) else "end"
                return result("BEHAVIOR_FAIL", f"output {emitted} expected {want}, got {data:x}", cycle+1)
            if first is None:
                first = cycle
        held = data if not ready(cycle, burst) else None
        problem = schedule(cycle, accepted, emitted, data is not None)
        if problem:
            return result(*problem, cycle + 1)
        if data is not None and held is None:
            emitted += 1
            if emitted == len(expected):
                finish = cycle + 1
    if finish is None or finish > limit or accepted != inputs:
        return result("QOS_FAIL", "incomplete stream or timeout", len(events))
    if len(events) != finish + GUARD:
        return result("INSUFFICIENT_EVIDENCE", "missing drain guard", finish)
    return result("PASS", "", finish)
