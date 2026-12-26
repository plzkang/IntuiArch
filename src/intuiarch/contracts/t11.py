"""T11. Cross-check the exhaustive radar oracle with a rolling CFAR and DFT."""
from heapq import nsmallest

from . import _radar as radar

TOP, FAMILIES, WORK_UNIT = radar.TOP, radar.FAMILIES, radar.WORK_UNIT
SPEC = """T11. Build a synthesizable 4D imaging radar detector with two or more
connected modules. Use this exact top.
module radar_imager(
 input wire clk, rst, in_valid, resp_valid,
 input wire [255:0] iq, input wire [31:0] phase,
 output wire read_valid, output wire [11:0] read_cell,
 output wire out_valid, output wire [35:0] point, input wire out_ready
);

Rising edges, 3 synchronous active-high reset edges. Process two frames. At each
frame start accept one cell per cycle for 4096 consecutive in_valid cycles. Frame 0
starts immediately after reset, frame 1 immediately after frame 0's last transfer.
No input stalls. Cell index c=32*r+d, range r=0..127, Doppler d=0..31, streamed
from 0 up. Antenna j=4*y+x, x,y=0..3. iq[16*j+:16] is signed int8 real in low
byte, signed int8 imaginary in high byte. phase[2*j+:2] is that antenna's
calibration in quarter turns, constant within a frame.

P(c) is sum over all 16 antennas of real^2+imag^2. For each cell enumerate offsets
dr,dd with max(abs(dr),abs(dd))=2 (outer ring of 5x5). Discard out-of-range r;
Doppler wraps modulo 32. Pass CFAR iff P(c)*ring_count > 4*sum_ring_power.
Also require a local maximum in the centered 3x3 with the same boundary rules;
equal power favors smaller linear cell index. Sort qualifying peaks by descending
P, then ascending index. Keep the first 64. Scan all cells even in dense scenes.

After the frame's input burst, re-read every retained cell on the external port
before offering its point. Each read_valid edge issues one read_cell request.
Three cycles later resp_valid=1 and iq holds that same cell. You may issue one
per cycle, at most 128 distinct reads per frame, no repeated address. Extra
candidate reads are allowed. Do not leave outstanding reads at frame completion.

For every peak, scan all 16 beam bins (azimuth a, elevation e, both 0..3). For each
bin sum all 16 complex channels multiplied by i^(phase_j - x*a - y*e), i=sqrt(-1).
An exponent 1 rotates (real,imag) to (-imag,real). Select maximum squared complex
magnitude, ties favor smaller 4*e+a. Use exact signed integer arithmetic.
Example: 16 channels all (3,0) with phase=0 yield P=144 and winning bin (0,0).

Output exactly 64 transfers per frame in sorted order then idle. Pack point[11:0]=c,
[31:12]=P, [33:32]=a, [35:34]=e. Pad unused entries with 36'b0. No output during
input burst. Hold out_valid and point while stalled; transfer when both out_valid
and out_ready. Worst output stalls 22 cycles. Finish each frame in at most 131072
cycles including scan and drain. Every frame counts once. Tests cover sparse,
dense tied peaks, threshold and wrap boundaries, recalibration and backpressure.

Dense scenes exceed 64 candidates and include a stronger peak in the final range
row. Show concurrent readback by issuing a second read before the first returns
at least once in every frame with 64 retained cells. All outstanding reads,
including extra candidates, count toward the read bound. Report padding even
for sparse scenes. Calibration can change at the exact frame boundary.
"""
drive = radar.drive
observe = radar.observe
activity_window = radar.activity_window
account_work = radar.account_work
reference = radar.reference


def make_case(family,seed):
    case = radar.make_case(family,seed)
    for f,frame in enumerate(case["frames"]):
        if family=="dense":
            # A strict winner outside every earlier prefix rules out truncating
            # the scan on the 64th peak. Its bin changes across the boundary.
            frame["cube"][-1] = radar._target(frame["phase"], 3-f, 2+f, 126)
        if family=="calibration":
            frame["cube"][0] = radar._target(frame["phase"], 2+f, 3-f, 127)
    return case


def _complex(word):
    data = word.to_bytes(32,"little")
    return [complex(a-256*(a>=128),b-256*(b>=128)) for a,b in zip(data[::2],data[1::2])]


def _dft(cube, cell, phase):
    # Separable four-point forward DFT after correcting each antenna.
    channels = [v*1j**((phase>>(2*j))&3) for j,v in enumerate(_complex(cube[cell]))]
    az = [[sum(channels[4*y+x]*(-1j)**(a*x) for x in range(4)) for y in range(4)]
          for a in range(4)]
    powers = [abs(sum(az[a][y]*(-1j)**(e*y) for y in range(4)))**2
              for e in range(4) for a in range(4)]
    return max(range(16),key=lambda i: round(powers[i]))


def audit(frame):
    """Integral-image box difference, local selection, bounded heap and separable DFT."""
    cube = frame["cube"]
    power = [int(sum((v*v.conjugate()).real for v in _complex(w))) for w in cube]
    integral = [[0]*37]
    for row in range(128):
        run = 0
        line = [0]
        for col in range(-2,34):
            run += power[row*32+col%32]
            line.append(run+integral[-1][col+3])
        integral.append(line)

    def box(radius):
        start, stop = max(0,r-radius), min(128,r+radius+1)
        left, right = c+2-radius, c+3+radius
        return (integral[stop][right]-integral[stop][left]-
                integral[start][right]+integral[start][left], (stop-start)*(right-left))

    candidates = []
    passed = equal = 0
    for idx,p in enumerate(power):
        r,c = divmod(idx,32)
        outer,n = box(2)
        inner,k = box(1)
        margin = p*(n-k)-4*(outer-inner)
        equal += int(margin==0)
        if margin <= 0:
            continue
        passed += 1
        neighbors = [32*y+x%32 for y in range(max(0,r-1),min(128,r+2)) for x in range(c-1,c+2)]
        if min(neighbors,key=lambda i:(-power[i],i)) == idx:
            candidates.append(idx)
    top = nsmallest(64,candidates,key=lambda i:(-power[i],i))
    result = [i | power[i]<<12 | _dft(cube,i,frame["phase"])<<32 for i in top]
    return (result+[0]*(64-len(result)),
            dict(scanned=len(power),threshold_equal=equal,cfar_pass=passed,
                 candidates=len(candidates),retained=len(top),suppressed=passed-len(candidates)))


def check(case,events):
    result = radar.check(case,events)
    if result["status"] != "PASS":
        return result
    coverage = []
    n = 0
    for frame in case["frames"]:
        points, stats = audit(frame)
        if points != reference(frame):
            return dict(status="INFRA_ERROR",detail="radar oracles disagree",cycles=n,work=0)
        start = n
        pending, sent, peak = [],0,0
        while sent < 64:
            addr,point = events[n]
            pending = [c for c in pending if c>n]
            if addr is not None:
                pending.append(n+3)
                peak = max(peak,len(pending))
            if point is not None and radar._ready(n-start,case["family"]=="calibration"):
                sent += 1
            n += 1
        stats.update(peak_reads=peak,cycles=n-start)
        if stats["retained"]==64 and peak<2:
            return dict(status="MECHANISM_FAIL",detail="serialized channel readback",cycles=n,work=0)
        coverage.append(stats)
    return dict(result,coverage=coverage)
