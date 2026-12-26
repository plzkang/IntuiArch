"""Radar scenes, pin-level replay and exhaustive reference detector."""
from random import Random
import re

TOP = "radar_imager"
FAMILIES = ("sparse", "dense", "wrap", "calibration")
WORK_UNIT = "radar frames"
CELLS = 128*32
LIMIT = 131072
GUARD = 4


def _sample(real, imag):
    return (real & 255) | ((imag & 255) << 8)


def _target(phase, a, e, amplitude):
    value = 0
    rotations = [(1, 0), (0, 1), (-1, 0), (0, -1)]
    for j in range(16):
        x, y = j % 4, j//4
        u, v = rotations[(a*x + e*y - (phase >> (2*j))) % 4]
        value |= _sample(u*amplitude, v*amplitude) << (16*j)
    return value


def make_case(family, seed):
    if family not in FAMILIES:
        raise ValueError("unknown T11 family")
    rng = Random(f"radar:{family}:{seed}")
    frames = []
    for epoch in range(2):
        phase = rng.getrandbits(32)
        cube = [sum(_sample(rng.randint(-2, 2), rng.randint(-2, 2)) << (16*j) for j in range(16))
                for _ in range(CELLS)]
        if family == "dense":
            peaks = [r*32+d for r in range(1, 128, 3) for d in range(1, 31, 3)]
        elif family == "wrap":
            peaks = [0, 31, 64*32, 64*32+31, 127*32+31]
        else:
            peaks = rng.sample(range(CELLS), 11 if family == "sparse" else 93)
        for index in peaks:
            amp = 63 if family == "wrap" else rng.choice((21, 55, 111, 111))
            cube[index] = _target(phase, rng.randrange(4), rng.randrange(4), amp)
        if family == "wrap":
            for row, delta in ((24, 0), (36, 1)):
                for r in range(row-2, row+3):
                    for d in range(-2, 3):
                        cube[32*r+d%32] = sum(1 << (16*j) for j in range(16))
                # P=64 equals 4 times the noise floor. The second patch is just above it.
                cube[32*row] = sum(2 << (16*j) for j in range(16)) + delta
        frames.append(dict(phase=phase, cube=cube))
    return dict(family=family, seed=seed, frames=frames)


def _signed(value):
    return (value & 127) - (value & 128)


def _channels(word):
    return [(_signed(word >> i), _signed(word >> (i+8))) for i in range(0, 256, 16)]


def _beam(word, phase):
    channels = _channels(word)
    scores = []
    for beam in range(16):
        e, a = divmod(beam, 4)
        real = imag = 0
        for j, (u, v) in enumerate(channels):
            turn = ((phase >> (2*j)) - (j%4)*a - (j//4)*e) % 4
            re, im = ((u, v), (-v, u), (-u, -v), (v, -u))[turn]
            real += re
            imag += im
        scores.append(real*real + imag*imag)
    return scores.index(max(scores))


def reference(frame):
    power = [sum(u*u+v*v for u, v in _channels(word)) for word in frame["cube"]]
    peaks = []
    for cell, strength in enumerate(power):
        r, d = divmod(cell, 32)
        total = count = 0
        best = True
        for row in range(max(0, r-2), min(128, r+3)):
            for dx in range(-2, 3):
                idx = 32*row + (d+dx)%32
                if abs(dx)==2 or abs(row-r)==2:
                    count += 1
                    total += power[idx]
                elif (power[idx], -idx) > (strength, -cell):
                    best = False
        if best and strength*count > 4*total:
            peaks.append(cell)
    peaks.sort(key=lambda c: (-power[c], c))
    values = [c | (power[c] << 12) | (_beam(frame["cube"][c], frame["phase"]) << 32)
              for c in peaks[:64]]
    return values + [0]*(64-len(values))


def _ready(cycle, burst):
    return cycle%13 != 8 and (not burst or cycle%64 < 44)


def drive(case):
    words = [w for frame in case["frames"] for w in frame["cube"]]
    init = "\n".join(f"    cube[{i}]=256'h{value:064x};" for i, value in enumerate(words))
    steady = int(case["family"] != "calibration")
    return f"""
module tb;
  reg clk,rst,in_valid,resp_valid,out_ready;
  reg [255:0] cube [0:8191],iq;
  reg [31:0] phase;
  wire read_valid,out_valid;
  wire [11:0] read_cell;
  wire [35:0] point;
  reg [11:0] q0,q1,q2,request;
  reg [2:0] pending;
  reg issue,take;
  integer n,f,c,num;
  {TOP} dut(.*);
  initial begin
    clk=0;rst=1;in_valid=0;resp_valid=0;out_ready=0;iq=0;phase=0;
    pending=0;f=0;c=0;num=0;
{init}
    repeat(3) begin #5 clk=1; #5 clk=0; end
    rst=0;
    for(n=0;n<{2*LIMIT+GUARD};n=n+1) begin
      phase=f==0 ? 32'h{case["frames"][0]["phase"]:08x} : 32'h{case["frames"][1]["phase"]:08x};
      in_valid=f<2 && c<4096;
      resp_valid=pending[2];
      iq=in_valid ? cube[f*4096+c] : (resp_valid ? cube[f*4096+q2] : 256'b0);
      out_ready=(c%13!=8) && ({steady} || c%64<44);
      #5;
      issue=read_valid; request=read_cell; take=out_valid && out_ready;
      $display("R %0d %b %h %b %h",n,issue,issue?request:12'b0,out_valid,out_valid?point:36'b0);
      clk=1; #5 clk=0;
      q2=q1; q1=q0; q0=request; pending={{pending[1:0],issue}};
      c=c+1;
      if(take) num=num+1;
      if(num==64) begin f=f+1; c=0; num=0; end
      if((f==2 && c=={GUARD}) || c=={LIMIT}) $finish(0);
    end
    $finish(0);
  end
endmodule
"""


def observe(stdout):
    events = []
    for i, line in enumerate(stdout.splitlines()):
        m = re.fullmatch(r"R (\d+) ([01]) ([0-9a-fA-F]{3}) ([01]) ([0-9a-fA-F]{9})", line)
        if not m or int(m[1]) != i or i >= 2*LIMIT+GUARD:
            raise ValueError(f"invalid radar bus at cycle {i}: {line[:96]}")
        events.append((int(m[3], 16) if m[2]=="1" else None, int(m[5], 16) if m[4]=="1" else None))
    if not events:
        raise ValueError("empty T11 trace")
    return events


def activity_window(events):
    return 0, len(events)-GUARD


def account_work(events):
    return 2 if events else 0


def check(case, events):
    expected = [reference(frame) for frame in case["frames"]]
    reads = [{}, {}]
    epoch = cycle = count = 0
    held = None
    burst = case["family"] == "calibration"

    def verdict(status, detail, n):
        return dict(status=status, detail=detail, work=account_work(events) if status=="PASS" else 0,
                    cycles=n, reads=[len(r) for r in reads])

    for n, (addr, point) in enumerate(events, 1):
        if epoch==2:
            if addr is not None or point is not None:
                return verdict("BEHAVIOR_FAIL", "traffic after final frame", n)
            cycle += 1
            continue
        if cycle >= LIMIT:
            return verdict("QOS_FAIL", f"frame {epoch} exceeded deadline", n)
        if cycle < CELLS and (addr is not None or point is not None):
            return verdict("BEHAVIOR_FAIL", "request or point before scan complete", n)
        if addr is not None:
            if addr in reads[epoch]:
                return verdict("BEHAVIOR_FAIL", f"duplicate read of {addr}", n)
            reads[epoch][addr] = cycle+3
            if len(reads[epoch]) > 128:
                return verdict("QOS_FAIL", "read budget exceeded", n)
        if held is not None and point != held:
            return verdict("BEHAVIOR_FAIL", "stalled point changed", n)
        if point is not None:
            target = expected[epoch][count]
            if point != target:
                return verdict("BEHAVIOR_FAIL",
                               f"frame {epoch} rank {count}: expected {target:x}, got {point:x}", n)
            if point and reads[epoch].get(point & 4095, LIMIT+1) > cycle:
                return verdict("MECHANISM_FAIL", f"rank {count} lacks completed read", n)
            held = point if not _ready(cycle, burst) else None
            if held is None:
                count += 1
        if count==64:
            if max(reads[epoch].values(), default=0) > cycle:
                return verdict("BEHAVIOR_FAIL", "frame completed with pending read", n)
            epoch += 1
            count = cycle = 0
        else:
            cycle += 1
    if epoch != 2:
        return verdict("QOS_FAIL", "incomplete radar stream", len(events))
    if cycle != GUARD:
        return verdict("INSUFFICIENT_EVIDENCE", "missing drain guard", len(events))
    return verdict("PASS", "", activity_window(events)[1])
