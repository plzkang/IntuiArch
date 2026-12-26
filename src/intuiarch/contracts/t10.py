"""T10. Cross-check integer detection against antenna-domain cancellation."""
from fractions import Fraction

from . import _stream
from . import _detector as detector

TOP, FAMILIES, WORK_UNIT = detector.TOP, detector.FAMILIES, detector.WORK_UNIT
SPEC = """T10. Implement a 32 Rx x 8 layer uplink detector in multiple connected
synthesizable modules. Use this top and the frozen fixed-point math below.
module mimo_detector(
 input wire clk, rst, in_valid,
 input wire [143:0] in_data, output wire in_ready,
 output wire out_valid, output wire [63:0] out_data, input wire out_ready
);

Rising edges, 3 synchronous active-high reset edges. Transfer only on valid && ready.
Source holds each input until accepted. Hold output valid/data under backpressure.
Two epochs, each a new 32x8 complex channel H per context followed by 1..3 symbol
groups of 32-entry complex y per context. For H and each group separately, inputs
are antenna rows 0..31, contexts 0,1,2,3 interleaved within each row. No gaps.

in_data[129:128]=context, bit130=1 for H or 0 for y, bit131=1 for 256-QAM else
64-QAM, bit132=epoch (0,1), [137:133]=row, [141:138]=noise N (1..15),
[143:142]=number of symbol groups (1,2,3). N and modulation are fixed in each
context of each epoch. Each H payload is 8 user lanes. User j occupies bits
[16*j +:16] with signed 8-bit real low and signed 8-bit imaginary high, each
-7..7. y uses [15:0] signed real and [31:16] signed imaginary. Ignore upper payload.
H can change completely between epochs. Keep all four contexts distinct.

For each group in order emit context 0..3 in order and within a context users
0..7 in order. Do not assert output before the last y row of its context has
been accepted. Overlap epochs: accept at least 32 H beats from epoch 1 before
offering epoch 0's last two contexts. Finish within 80000 cycles
including stalls, then idle. Output backpressure can last up to 19 cycles.

Math: G=conjugate_transpose(H)*H, z=conjugate_transpose(H)*y. Use exact signed
integer complex products and wide sums. For each user i set D_i=real(G_ii)+N.
Round divisions on each component to nearest with ties away from zero. Limit each
component of the following Q3 estimates to [-8*L,+8*L], L=7 for 64, 15 for 256.
First compute a_i=clip(round(8*z_i/D_i)) for ALL users. Then simultaneously
b_i=clip(round((8*z_i - sum over j!=i of G_ij*a_j)/D_i)). No in-place updates.

For real then imaginary component t of b_i, enumerate m=0..L. Point=8*(2*m-L),
label=m XOR (m>>1), distance=(t-point)^2. For each label bit from LSB up (3
bits for L=7, 4 for L=15), take minimum distances d0,d1 for bit=0,1 respectively.
LLR=clip(round((d1-d0)/(4*N)),-127,127). Pack one signed byte per bit, real
first then imaginary, starting at out_data[7:0]. Unused top bytes zero. Example:
t=0, L=7, N=4 gives bytes 32,-96,0. A positive LLR favors bit zero.

Tests cover reuse, rapid channel updates, near-collinearity, mixed modulation and
backpressure. Two contexts per epoch use each modulation. Work counts real soft
bits only. This numerical kernel excludes RF, coding and higher layers.

The integer oracle is cross-checked against rational antenna-domain cancellation.
A separate diagnostic counts bit errors against transmitted symbols using the
signs of delivered bytes (zero favors bit 0). Exact LLR values, including
magnitudes and saturation, determine correctness. The four cases contain
3, 1, 2 and 2 symbol groups per epoch, respectively. Context IDs 0 and 2 use
64-QAM in epoch 0 and 256-QAM in epoch 1. IDs 1 and 3 use the opposite order.
"""
make_case = detector.make_case
drive = detector.drive
observe = detector.observe
activity_window = detector.activity_window
account_work = detector.account_work
reference = detector.reference


def _complex(word, size):
    raw = word.to_bytes(18,"little")
    return complex(int.from_bytes(raw[:size],"little",signed=True),
                   int.from_bytes(raw[size:2*size],"little",signed=True))


def _round(x):
    # Fraction.__round__ uses ties-to-even. Detector ties go away from zero.
    return (1 if x >= 0 else -1) * int(abs(x)+Fraction(1,2))


def _bytes(t, bits, noise):
    levels = range(-(2**bits-1), 2**bits, 2)
    candidates = [((i ^ (i//2)), (t-v)**2) for i,v in enumerate(levels)]
    for b in range(bits):
        low, high = [min(cost for label,cost in candidates if (label>>b)&1 == flag)
                     for flag in (0,1)]
        yield min(127,max(-127,_round(16*(high-low)/noise))) & 255


def antenna_reference(case):
    """Independent matched filter. Gaussian integer sums fit exactly in binary64.

    Fractions keep every normalized symbol and all soft distances exact. Remove
    interference from each antenna before filtering, without forming a Gram matrix.
    """
    data = case["words"]
    half = len(data)//2
    outputs = []
    for epoch in (0,half):
        for group in range(epoch+128,epoch+half,128):
            for c in range(4):
                h = [[_complex(w >> (16*j),1) for j in range(8)]
                     for w in data[epoch+c:epoch+128:4]]
                y = [_complex(w,2) for w in data[group+c:group+128:4]]
                noise = (data[group+c] >> 138) & 15
                bits = 3+((data[group+c]>>131)&1)
                bound = (1 << bits)-1

                def estimate(i, obs):
                    z = sum(row[i].conjugate()*r for row,r in zip(h,obs,strict=True))
                    norm = int(sum((row[i].conjugate()*row[i]).real for row in h))+noise
                    return tuple(Fraction(max(-8*bound,min(8*bound,_round(Fraction(int(8*v),norm)))),8)
                                 for v in (z.real,z.imag))

                start = [complex(*estimate(i,y)) for i in range(8)]
                for i in range(8):
                    residual = [r-sum(row[j]*start[j] for j in range(8) if j!=i)
                                for r,row in zip(y,h,strict=True)]
                    symbols = estimate(i,residual)
                    values = bytes(v for t in symbols for v in _bytes(t,bits,noise))
                    outputs.append(int.from_bytes(values,"little"))
    return outputs


def bit_errors(case, delivered):
    """Read actual sign bits, independent of the oracle's predicted LLR values."""
    totals = {name: dict(bits=0,errors=0) for name in ("64","256")}
    stride = len(case["words"])//2
    for i,(word,labels) in enumerate(zip(delivered,case["labels"],strict=True)):
        epoch = int(i >= len(delivered)//2)
        modulation = 3 + (case["words"][epoch*stride+(i//8)%4]>>131 & 1)
        row = totals[str(1 << (2*modulation))]
        decisions = sum(((word>>(8*k+7)) & 1)<<k for k in range(2*modulation))
        row["errors"] += (decisions ^ (labels[0] | labels[1]<<modulation)).bit_count()
        row["bits"] += 2*modulation
    for row in totals.values():
        row["ber"] = row["errors"]/row["bits"]
    return totals


def check(case, events):
    expected = reference(case)
    if expected != antenna_reference(case):
        return dict(status="INFRA_ERROR", detail="MIMO integer/rational disagreement", cycles=0,work=0)
    half = len(expected)//2
    stride = len(case["words"])//2
    overlap = 0

    def schedule(cycle, accepted, emitted, valid):
        nonlocal overlap
        if valid:
            epoch,index = divmod(emitted,half)
            group,lane = divmod(index,32)
            if accepted < stride*epoch+128*(group+1)+125+lane//8:
                return "BEHAVIOR_FAIL","publication before final antenna"
            if emitted==half-16:
                overlap = accepted-stride
                if overlap < 32:
                    return "MECHANISM_FAIL","late channel replacement"

    burst = case["family"]=="mixed"
    result = _stream.check(events, len(case["words"]), expected, detector.LIMIT, burst,
                           schedule, account_work(events))
    if result["status"]=="PASS":
        actual = [v for cycle,(_,v) in enumerate(events) if v is not None and _stream.ready(cycle,burst)]
        result.update(channel_overlap_beats=overlap, decisions=bit_errors(case,actual),
                      exact_oracle_words=len(actual))
    return result
