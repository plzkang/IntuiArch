"""T09 candidate. AV1 10-bit scalar filtering, with no bitstream or super-resolution."""
from functools import lru_cache
from random import Random
import re

TOP = "av1_filter"
FAMILIES = ("directional", "stripes", "switch", "backpressure")
WORK_UNIT = "luma pixels"
_WIDTH = (64, 32, 24, 64)
SECOND = 16
HEIGHT = 128
LEAD_ROWS = 128
FIRST_PER_COLUMN = 6144
CYCLES_PER_PIXEL = 400
GUARD = 4
SPEC = """T09 AV1 post-deblock 10-bit YUV 4:2:0 restoration. Use multiple connected modules.
module av1_filter(
 input wire clk, rst, in_valid,
 input wire [28:0] in_data, output wire in_ready,
 output wire out_valid, output wire [9:0] out_data, input wire out_ready
);
Rising edges, three synchronous high reset edges. Each port transfers on valid && ready.
Inputs remain valid until accepted. Hold output valid and data under stalls. Two frames
back-to-back, Y then U then V raster order. First luma plane W x 128, W=24, 32 or 64,
second 16 x 128. Chroma planes are half width and height. Input [28:18]=frame
luma width, [17:16]=restoration mode, [15:14]=secondary code, [13:10]=primary level,
[9:0]=deblocked X. Output one restored pixel per input in order. No superresolution.
No external memory. Accept at most 128*W pixels ahead of delivered output
(including this edge's input, before delivery), no output before its input. First whole
line by 6144*W cycles. Finish within 400 cycles per input plus 8192 total, then idle.
Backpressure includes up to 19 consecutive stalls and extra line-end stalls.

Use AV1 1.0.0 with Errata 1, sections 7.15 and 7.17. Frozen subset follows libaom
3.12.1 integer scalar kernels. Signed >> rounds down, / below is integer division.
No frame, block or stripe may borrow a sample from another plane. For each 8x8 luma
block determine direction d. For pixel row i, column j within block, accumulate
(X>>2)-128 on lines indexed by i+j, i+j/2, i, 3+i-j/2, 7+i-j, 3-i/2+j, j, i/2+j
for directions 0..7 respectively. Cost is sum over nonempty lines of
(line_sum^2)*(840/line_length). Highest cost wins, ties smallest d. Variance
V=(cost[d]-cost[(d+4)%8])>>10. Use this d on corresponding 4x4 U and V blocks.
Primary strength P=4*level. For Y only adjust to 0 if V=0 else
(P*(4+min(12,floor(log2(max(1,V>>6)))))+8)>>4. Secondary strength S=4*{0,1,2,4}[code].
If level=0 use d=0 for filtering. Damping D=5 for Y, 4 for U,V.
For directions 0..7, the (dx,dy) tap pairs are
[(1,-1),(2,-2)], [(1,0),(2,-1)], [(1,0),(2,0)], [(1,0),(2,1)],
[(1,1),(2,2)], [(0,1),(1,2)], [(0,1),(0,2)], [(0,1),(-1,2)].
For both signs of each offset on d use weights (3,3) if (P>>2) odd else (4,2).
On both (d+2)%8 and (d+6)%8 use (2,1). Skip out-of-plane taps and zero strengths.
Constrain neighbor minus center v for strength s to sign(v)*min(abs(v),
max(0,s-(abs(v)>>max(0,D-floor(log2(s)))))). Sum weighted results as t.
C=X+((t+8-(t<0))>>4). If both P,S nonzero, clamp C to min/max of center and
used neighbors. Both strengths zero gives bypass.

Y restoration stripes start at rows 0,56,120. U,V start at 0,28,60. Within one
stripe R uses C. Outside the stripe use X for the first two adjacent rows and
repeat the second for the third. At frame edges replicate C. Clamp horizontal
coordinates to plane. Modes 0 and 1 output C. Mode 2 Wiener uses 7 taps on each
axis Y [1,-4,12,110,12,-4,1] or UV [0,-4,12,112,12,-4,0]. Horizontally convolve R,
H=clip((sum+65540)>>3,0,32767). Vertically convolve H, output (sum-1048576+1024)>>11.

Mode 3 SGRPROJ index 4, xqd=(-12,32). For radii r=2 and r=1, at each support
center (may be outside stripe), sum R and R squared over (2*r+1)^2=n pixels to u,v.
p=max(0,n*((v+8)>>4)-((u+2)>>2)^2), z=min(255,(p*s+524288)>>20) with s=70 or 1295
respectively. A=256 if z=255 else max(1,(256*z+(z+1)/2)/(z+1)).
B=((256-A)*u*J+2048)>>12, J=164 for r=2 and 455 for r=1.
Using the output pixel's C throughout, sum weights*(A*C+B) as t for each radius.
r=1 use 3x3 support with corner weight 3 and others 4, F1=(t+256)>>9.
r=2 on even rows use three centers in each of rows above and below, on odd rows
use three centers in this row. Weights (5,6,5). F2=(t+256)>>9 for even rows,
(t+128)>>8 for odd. Output C+((-12*(F2-16*C)+108*(F1-16*C)+1024)>>11).
Clip every output to 0..1023. Example: all 400s stay 400. Handle directional
texture, odd block counts, stripe edges, mode changes and frame switches.
"""

_OFFSETS = (((1,-1),(2,-2)), ((1,0),(2,-1)), ((1,0),(2,0)), ((1,0),(2,1)),
            ((1,1),(2,2)), ((0,1),(1,2)), ((0,1),(0,2)), ((0,1),(-1,2)))


def make_case(family, seed):
    kind = FAMILIES.index(family)
    return dict(family=family, seed=seed, width=_WIDTH[kind], kind=kind,
                state=Random(f"av1-10:{family}:{seed}").getrandbits(32))


def _planes(case):
    for frame, width in enumerate((case["width"], SECOND)):
        for plane in range(3):
            s = int(plane != 0)
            yield frame, plane, width >> s, HEIGHT >> s


def _count(case):
    return 192*(case["width"]+SECOND)


def _pixels(case):
    """Same source recurrence as the testbench. The DUT sees pixels and parameters only."""
    state, kind = case["state"], case["kind"]
    for frame, plane, width, height in _planes(case):
        sub = int(plane != 0)
        pixels, modes, strengths = [], [], []
        for y in range(height):
            for x in range(width):
                state = (1664525*state + 1013904223) & 0xffffffff
                noise = state >> 22
                block = (x >> (6-sub)) + 3*(y >> (6-sub)) + 2*frame + plane
                ru = 7 if kind == 1 else 6
                mode = ((x >> (ru-sub)) + min((128>>ru)-1, ((y<<sub)+8)>>ru) + plane + frame + kind) % 4
                if kind == 0:
                    value = 60 + ((x + (1+block%3)*y) % 11)*89 + noise%16
                elif kind == 1:
                    value = 996*((((y<<sub)+8)//64 + x//8) % 2) + noise%28
                elif kind == 2:
                    value = noise
                else:
                    value = 700*frame + noise%324
                pixels.append(value)
                modes.append(mode)
                strengths.append((0, 0) if block%5==0 else (3+block%13, 1+block%3))
        yield width, height, sub, pixels, modes, strengths


def direction(pixels, stride, start):
    lines = [[0]*15 for _ in range(8)]
    lens = [[0]*15 for _ in range(8)]
    for y in range(8):
        for x in range(8):
            value = (pixels[start+y*stride+x] >> 2) - 128
            for d, k in enumerate((y+x,y+x//2,y,3+y-x//2,7+y-x,3-y//2+x,x,y//2+x)):
                lines[d][k] += value
                lens[d][k] += 1
    costs = [sum(v*v*(840//n) for v,n in zip(row, sizes) if n)
             for row,sizes in zip(lines,lens)]
    best = costs.index(max(costs))
    return best, (costs[best]-costs[best^4]) >> 10


def _params(d, var, level, sec, sub):
    p = level*4
    if not sub:
        scale = min(12, max(0, (var >> 6).bit_length()-1))
        p = (p*(4+scale)+8) >> 4 if var else 0
    return d if level else 0, p, (0,4,8,16)[sec], 5-sub


@lru_cache(None)
def _taps(d, p, s, damping):
    taps = []
    for direction, strength, weights in [(d,p,(3,3) if p & 4 else (4,2)),
                                         (d^2,s,(2,1)), ((d^2)^4,s,(2,1))]:
        if not strength:
            continue
        shift = max(0, damping - (strength.bit_length()-1))
        for (dx,dy), w in zip(_OFFSETS[direction], weights):
            for sign in (-1,1):
                taps.append((sign*dx,sign*dy,w,shift,strength))
    return taps


def cdef(width, height, sub, pixels, strengths, directions):
    size = 8 >> sub
    out = pixels.copy()
    for row in range(0,height,size):
        for col in range(0,width,size):
            idx = row*width+col
            if not sub:
                directions[row//size,col//size] = direction(pixels, width, idx)
            d,p,s,damp = _params(*directions[row//size,col//size], *strengths[idx], sub)
            taps = _taps(d,p,s,damp)
            if not taps:
                continue
            for y in range(row,row+size):
                for x in range(col,col+size):
                    pos = y*width+x
                    center = low = high = pixels[pos]
                    total = 0
                    for dx,dy,w,shift,t in taps:
                        if 0 <= x+dx < width and 0 <= y+dy < height:
                            n = pixels[pos+dx+dy*width]
                            if n < low:
                                low = n
                            if n > high:
                                high = n
                            diff = n-center
                            a = abs(diff)
                            limit = t-(a >> shift)
                            if limit > 0:
                                total += w*(1 if diff >= 0 else -1)*min(a, limit)
                    c = center + ((total+8-(total<0)) >> 4)
                    out[pos] = min(high,max(low,c)) if p and s else c
    return out


def stripe(raw, enhanced, w, h, start, end):
    """Three halo rows/columns. Off-stripe deblocked rows only exist inside a plane."""
    rows = []
    for y in range(start-3, end+3):
        if y < 0 or y >= h or start <= y < end:
            source = enhanced
            row = min(h-1,max(0,y))
        else:
            source = raw
            row = min(end+1,max(start-2,y))
        line = source[w*row:w*(row+1)]
        rows.append([line[0]]*3 + line + [line[-1]]*4)
    return rows


def restore(rows, modes, sub):
    """Process a stripe, using summed-area tables for the two guided filters."""
    w, h = len(rows[0])-7, len(rows)-6
    taps = (0,-4,12,112,12,-4,0) if sub else (1,-4,12,110,12,-4,1)
    sums = [[0]*(w+8)]
    squares = [[0]*(w+8)]
    for row in rows:
        s = q = 0
        line, line2 = [0], [0]
        for col,v in enumerate(row,1):
            s += v
            q += v*v
            line.append(s+sums[-1][col])
            line2.append(q+squares[-1][col])
        sums.append(line)
        squares.append(line2)

    @lru_cache(None)
    def horizontal(x,y):
        t = sum(c*rows[y][x+i] for i,c in enumerate(taps))
        return min(32767, max(0, (t+65540) >> 3))

    @lru_cache(None)
    def coeff(x,y,r):
        left,right,top,bottom = x+3-r,x+4+r,y+3-r,y+4+r
        u,v = (a[bottom][right]-a[top][right]-a[bottom][left]+a[top][left]
               for a in (sums,squares))
        n,scale,inv = (25,70,164) if r==2 else (9,1295,455)
        p = max(0,n*((v+8)>>4)-((u+2)>>2)**2)
        z = min(255,(p*scale+524288)>>20)
        a = 256 if z==255 else max(1,(256*z+(z+1)//2)//(z+1))
        return a, ((256-a)*u*inv+2048)>>12

    def guided(x,y,c,r):
        total = 0
        support = (-1,0,1) if r==1 else ((0,) if y%2 else (-1,1))
        for dy in support:
            for dx in (-1,0,1):
                a,b = coeff(x+dx,y+dy,r)
                weight = (3 if dx*dy else 4) if r==1 else (5 if dx else 6)
                total += weight*(a*c+b)
        return (total+128)>>8 if r==2 and y%2 else (total+256)>>9

    out = []
    for y in range(h):
        for x in range(w):
            c = rows[y+3][x+3]
            mode = modes[y*w+x]
            if mode==2:
                c = (sum(t*horizontal(x,y+i) for i,t in enumerate(taps))-1047552)>>11
            elif mode==3:
                f2 = guided(x,y,c,2)
                f1 = guided(x,y,c,1)
                c += (-12*(f2-16*c)+108*(f1-16*c)+1024)>>11
            out.append(min(1023,max(0,c)))
    return out


def reference(case):
    result, directions = [], {}
    for w,h,sub,pixels,modes,strengths in _pixels(case):
        enhanced = cdef(w,h,sub,pixels,strengths,directions)
        starts = [0,56>>sub,120>>sub,h]
        for start,end in zip(starts,starts[1:]):
            rows = stripe(pixels,enhanced,w,h,start,end)
            result.extend(restore(rows,modes[start*w:end*w],sub))
    return result


def drive(case):
    """Expand offers in the peer to avoid a large compiled ROM."""
    count, kind = _count(case), case["kind"]
    return f"""
module tb;
 reg clk,rst,in_valid,out_ready;
 reg [28:0] in_data;
 wire in_ready,out_valid;
 wire [9:0] out_data;
 reg [31:0] state;
 integer n,f,p,w,h,s,x,y,noise,bidx,m,level,sec,px,outcount,quiet,iw,ru,vg;
 reg take,send;
 localparam integer KIND={kind},WIDTH={case["width"]},TOTAL={count};
 av1_filter dut(.*);
 initial begin
    clk=0;rst=1;in_valid=0;in_data=0;out_ready=0;
    f=0;p=0;x=0;y=0;outcount=0;quiet=0;state=32'h{case["state"]:08x};
    repeat(3) begin #5 clk=1; #5 clk=0; end
    rst=0;
    for(n=0;n<{CYCLES_PER_PIXEL*count+8192+GUARD};n=n+1) begin
      in_valid=f<2;
      iw=f==0?WIDTH:{SECOND};
      s=p==0?0:1; w=iw>>s; h=128>>s;
      noise=(state*32'd1664525+32'd1013904223)>>22;
      bidx=(x>>(6-s))+3*(y>>(6-s))+2*f+p;
      ru=KIND==1?7:6; vg=((y<<s)+8)>>ru;
      if(vg>=(128>>ru)) vg=(128>>ru)-1;
      m=((x>>(ru-s))+vg+p+f+KIND)%4;
      level=bidx%5==0?0:3+bidx%13; sec=bidx%5==0?0:1+bidx%3;
      case(KIND)
        0: px=60+((x+(1+bidx%3)*y)%11)*89 + noise%16;
        1: px=996*((((y<<s)+8)/64+x/8)%2)+noise%28;
        2: px=noise;
        default: px=700*f+noise%324;
      endcase
      in_data=in_valid?{{iw[10:0],m[1:0],sec[1:0],level[3:0],px[9:0]}}:29'd0;
      out_ready=n%11!=6 && (KIND!=3 || (n%53<35 && (outcount%WIDTH!=WIDTH-1 || n%29>=10)));
      #5;
      take=in_valid && in_ready; send=out_valid && out_ready;
      if(take!==0 || out_valid!==0)
        $display("V %0d %b %b %h",n,take,out_valid,out_valid?out_data:10'b0);
      clk=1; #5 clk=0;
      if(take) begin
        state=state*32'd1664525+32'd1013904223;
        x=x+1;
        if(x==w) begin x=0;y=y+1;end
        if(y==h) begin y=0;p=p+1;end
        if(p==3) begin p=0;f=f+1;end
      end
      if(outcount==TOTAL) quiet=quiet+1;
      if(send) outcount=outcount+1;
      if(quiet==4 || (n>={FIRST_PER_COLUMN}*WIDTH && outcount<WIDTH)) begin
        $display("END %0d",n+1); $finish(0);
      end
    end
    $display("END %0d",n); $finish(0);
 end
endmodule
"""


def observe(stdout):
    limit = (max(_WIDTH)+SECOND)*192*CYCLES_PER_PIXEL + 8192 + GUARD
    events, ended = [], False
    for line in stdout.splitlines():
        m = re.fullmatch(r"V (\d{1,7}) ([01]) ([01]) ([0-3][0-9a-fA-F]{2})",line)
        end = re.fullmatch(r"END (\d{1,7})", line)
        if ended or not (m or end):
            raise ValueError(f"T09 invalid bus observation: {line[:80]}")
        cycle = int((m or end)[1])
        if not len(events) <= cycle <= limit:
            raise ValueError(f"T09 event out of range at {cycle}")
        events.extend([(0,None)]*(cycle-len(events)))
        if m:
            events.append((int(m[2]), int(m[4],16) if m[3]=="1" else None))
        else:
            ended = True
    if not ended:
        raise ValueError("T09 missing terminal observation")
    return events


def account_work(events):
    return sum(take for take,_ in events)*2//3


def activity_window(events):
    return 0, len(events)-GUARD


def ready(case, cycle, delivered):
    width = case["width"]
    return cycle%11 != 6 and (case["kind"]!=3 or
            (cycle%53<35 and (delivered%width != width-1 or cycle%29>=10)))


def check(case, events):
    width, count = case["width"], _count(case)
    accepted = delivered = 0
    first = held = finish = expected = None

    def fail(cycle, detail, status="BEHAVIOR_FAIL"):
        return dict(status=status, detail=detail, cycles=cycle+1, work=0)

    for cycle,(take,pixel) in enumerate(events):
        if finish is not None and (take or pixel is not None):
            return fail(cycle,"activity after drain")
        accepted += take
        if accepted > count or accepted-delivered > LEAD_ROWS*width:
            return fail(cycle,"external storage lead exceeded","MECHANISM_FAIL")
        if held is not None and pixel != held:
            return fail(cycle,"pixel changed under backpressure")
        if pixel is not None:
            if delivered >= accepted:
                return fail(cycle,"pixel offered before input")
            if expected is None:
                expected = reference(case)
            if pixel != expected[delivered]:
                return fail(cycle,f"pixel {delivered} expected {expected[delivered]}, got {pixel}")
            held = None if ready(case,cycle,delivered) else pixel
            if held is None:
                delivered += 1
                if delivered == width:
                    first = cycle+1
                if delivered == count:
                    finish = cycle+1
        if cycle+1 >= FIRST_PER_COLUMN*width and first is None:
            return fail(cycle,"first line missed deadline","QOS_FAIL")
    if finish is None or finish > CYCLES_PER_PIXEL*count+8192:
        return fail(len(events)-1,"stream did not drain in time","QOS_FAIL")
    if len(events) != finish+GUARD:
        return fail(len(events)-1,"missing drain guard","INSUFFICIENT_EVIDENCE")
    return dict(status="PASS", detail="", cycles=finish, work=account_work(events),
                first_line=first, planes=6, input_bytes=count*4, output_bytes=count*2)
