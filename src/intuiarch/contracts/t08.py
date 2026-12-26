"""Rolling replay windows, an independent full-duplex peer and credit ledger."""
from . import _link as codec

TOP, FAMILIES, WORK_UNIT = codec.TOP, codec.FAMILIES, codec.WORK_UNIT
LIMIT = 3000
N = 544
SPEC = """T08 Model. Build a bidirectional reliable digital chiplet adapter.
module link_adapter(
 input clk, rst, pause, grant, ready,
 input app_valid, input [9:0] app, output app_ready,
 input ack_valid, input [8:0] ack, input [5:0] credit_return,
 input rx_valid, input [26:0] rx, output [5:0] rx_credit,
 output tx_valid, output [26:0] tx, output rx_ack,
 output out_valid, output [9:0] delivered, output done
);
Rising edges. Synchronous active-high reset empties both 32-slot sliding
windows, resets both sequence counters and restores 32 peer credits.
No PHY. One continuous stream of 544 flits each direction, no batch
boundaries. Each direction independently numbers flits globally 0..543
across four streams. On wire use low 9 bits {epoch,8-bit sequence}.
Frame [26:8]={number[8:0],stream[1:0],payload[7:0]}, [7:0]=CRC-8. Start
crc=0, for bits 26 down to 8 compute f=crc[7]^bit then crc=(crc<<1)
^(f?8'h07:0) in 8 bits. Example number 0 stream 0 payload 1 gives 27'h107.

At each non-paused edge before done, app_ready MUST equal (accepted count
minus length of contiguous acknowledged prefix <32), before this edge's
ACK. Capture app={stream,payload} when app_valid and app_ready. Peer
holds each until captured. Emit tx_valid only on grant. First sends
must be in order, strictly after capture, and require one available peer
credit at START of edge. Debit once on first send. Add credit_return
after this edge, independently from ACKs. No credit charge on retry.

Match ACKs by exact nine-bit number against outstanding sent flits.
ACKs may arrive out of order. Ignore stale ACKs. On a selected first
send the frame is lost, with no ACK or an opposite-epoch ACK. All retries
succeed. ACK delay is 1 or 5 active edges. Retransmit each still unacked
frame after 8..64 active edge intervals, on grant, any retry order.
Release window positions only when the contiguous prefix advances.
Peer returns one credit per successful ACK in bundles, within 48 active
edges after ACK. Done must wait for all 32 credits to be restored.

Advertise rx_credit exactly 32 minus current receive FIFO occupancy before
each active edge. Peer offers rx_valid only with room. Assert rx_ack
combinationally exactly on reception of a good CRC frame with the next
expected nine-bit number. Enqueue that flit once and advance expectation
modulo 512. Ignore corrupted, old-epoch and duplicate frames. Peer replays
losses. Deliver accepted {stream,payload} on delivered in order exactly
once, earliest next edge. Pulse out_valid only on ready. All payload
fields ignored without strobes. Both sides can fill before grant/ready.
Pause freezes state, including timers. No valid inputs. All strobes and
app_ready low, rx_credit ignored. Longest pause 12 cycles. Grant/ready
initially withheld for 32 cycles then independently stalled for <=6
active edges at a time. Loss bursts <=10 consecutive first sends.

Pulse done on a separate active edge after all ACKs, peer credit returns
and deliveries, all output strobes including app_ready low on and after
done. Finish by cycle 2999 including pauses. At least one simultaneous
tx_valid and out_valid per trace. Count only 1088 unique payload bytes.
Cases stress healthy duplex, burst loss and delayed ACK, sequence wrap
with stale ACKs, and pauses during replay.
"""


def make_case(family, seed):
    windows = codec.windows(family, seed)
    tx = [x for w in windows for x in w["tx"]]
    rx = [x for w in windows for x in w["rx"]]
    loss = [1 if w["loss"] >> i & 1 else 0 for w in windows for i in range(32)]
    wire = []
    run = 0
    for n, frame in enumerate(rx):
        if run == 10:
            loss[n] = 0
        run = run+1 if loss[n] else 0
        if loss[n]:
            if n:
                wire.append(rx[n-1])
            wire.append(codec._frame(n ^ 256, (frame >> 8) & 1023))
            wire.append(frame ^ (1 << ((seed+n) % 27)))
        wire.append(frame)

    controls = []
    active = 0
    for c in range(LIMIT):
        w = windows[c // 128 % len(windows)]
        pause = family == "resume" and (c+seed%8) % 91 in range(42, 54)
        bit = active % 224 + 32
        grant = active >= 32 and (active % 5 == 0 or w["grant"] >> bit & 1)
        ready = active >= 32 and (active % 5 == 1 or w["ready"] >> bit & 1)
        controls.append(4 if pause else int(grant)*2 + int(ready))
        active += not pause
    return dict(family=family, seed=seed, tx=tx, rx=rx, wire=wire, loss=loss,
                controls=controls, stale=family != "bursts")


def drive(case):
    init = [f"   items[{i}]=10'h{x>>8 & 1023:x}; drop[{i}]={case['loss'][i]};"
            for i, x in enumerate(case["tx"])]
    init.extend(f"   link[{i}]=27'h{x:x};" for i, x in enumerate(case["wire"]))
    init.extend(f"   ctrl[{i}]={x};" for i, x in enumerate(case["controls"]))
    count = len(case["wire"])
    return f"""module tb;
 reg clk=0,rst=1,pause=0,grant=0,ready=0,app_valid=0,ack_valid=0,rx_valid=0;
 reg [9:0] app=0;
 reg [8:0] ack=0;
 reg [5:0] credit_return=0;
 reg [26:0] rx=0;
 wire app_ready,tx_valid,rx_ack,out_valid,done;
 wire [5:0] rx_credit;
 wire [26:0] tx;
 wire [9:0] delivered;
 link_adapter dut(.*);
 always #5 clk=~clk;
 reg [9:0] items[0:{N-1}];
 reg drop[0:{N-1}];
 reg [26:0] link[0:{count-1}];
 reg [2:0] ctrl[0:{LIMIT-1}];
 reg [8:0] numbers[0:{LIMIT+8}];
 reg feedback[0:{LIMIT+8}],good[0:{LIMIT+8}];
 integer c,t,i,j,n,used,owed,due,stop_at;
 reg lost,ended;
 initial begin
""" + "\n".join(init) + f"""
   for(c=0;c<{LIMIT+9};c=c+1) begin feedback[c]=0; good[c]=0; end
   repeat(3) @(negedge clk);
   rst=0; t=0; i=0; j=0; n=0; owed=0; used=0; stop_at={LIMIT}; ended=0;
   for(c=0;c<stop_at;c=c+1) begin
     {{pause,grant,ready}}=ended?3'b0:ctrl[c];
     app_valid=!pause && !ended && i<{N}; app=app_valid?items[i]:0;
     rx_valid=!pause && !ended && j<{count} && used<32; rx=rx_valid?link[j]:0;
     ack_valid=!pause && !ended && feedback[t]; ack=ack_valid?numbers[t]:0;
     credit_return=(!pause && !ended && t%48==32)?owed:0;
     @(posedge clk);
     $display("L %h %h %h %h %h %h %h %h %h %h %h %h %h",app_ready,tx_valid,
       tx_valid?tx:27'b0,rx_ack,out_valid,out_valid?delivered:10'b0,done,
       (pause || done || ended)?6'b0:rx_credit,ack_valid,ack,credit_return,rx_valid,rx);
     if(!pause && !ended) begin
       if(app_ready && app_valid) i=i+1;
       if(rx_valid) j=j+1;
       if(rx_ack) used=used+1;
       if(out_valid) used=used-1;
       owed=owed-credit_return;
       if(good[t]) owed=owed+1;
       if(tx_valid) begin
         lost=0;
         if(n<{N} && tx[26:18]==n[8:0]) begin lost=drop[n]; n=n+1; end
         due=t+((t%2==0)?5:1);
         feedback[due]=!lost || {int(case["stale"])};
         good[due]=!lost;
         numbers[due]=tx[26:18] ^ (lost?9'h100:9'h0);
       end
       t=t+1;
     end
     if(done && !ended) begin ended=1; stop_at=c+5; end
     @(negedge clk);
   end
   $finish(0);
 end
endmodule
"""


def observe(stdout):
    events = []
    for line in stdout.splitlines():
        fields = line.split()
        if len(fields) != 14 or fields[0] != "L":
            raise ValueError("invalid link telemetry")
        events.append(tuple(int(x, 16) for x in fields[1:]))
    return events


def account_work(events):
    return sum(e[4] for e in events) + sum(e[10] for e in events)


def activity_window(events):
    return 0, len(events)-4


def check(case, events):
    accepted = sent = base = t = incoming = delivered = pos = owed = 0
    credits = 32
    pending, feedback = {}, {}
    confirmed = set()
    retries = parallel = peak_tx = peak_rx = worst = reorder = exhausted = 0

    def fail(reason, status="BEHAVIOR_FAIL"):
        return dict(status=status, detail=f"cycle {c}: {reason}", work=0, cycles=c+1)

    for c, e in enumerate(events[:LIMIT]):
        app_ready, tx_valid, tx, rx_ack, out, value, done, space, av, ack, ret, rv, rx = e
        control = case["controls"][c]
        if control & 4:
            if any(e):
                return fail("activity while paused")
            continue
        reply = feedback.pop(t, None)
        expected_return = owed if t % 48 == 32 else 0
        if (av, ack, ret) != (int(reply is not None), reply[0] if reply else 0, expected_return):
            return fail("ACK or credit peer mismatch", "INFRA_ERROR")
        expect_rx = pos < len(case["wire"]) and incoming-delivered < 32
        if (rv, rx) != (int(expect_rx), case["wire"][pos] if expect_rx else 0):
            return fail("RX peer mismatch", "INFRA_ERROR")
        if done:
            if any(e[:6]) or base != N or credits != 32 or delivered != N or pos != len(case["wire"]):
                return fail("premature done or lost credit")
            if events[c+1:] != [(0,)*13]*4:
                return fail("missing quiet guard")
            if not parallel:
                return fail("no simultaneous TX and delivery", "MECHANISM_FAIL")
            return dict(status="PASS", detail="", cycles=c+1, work=account_work(events),
                        peak_tx=peak_tx, peak_rx=peak_rx, simultaneous=parallel, retries=retries,
                        worst_retry=worst, reordered_acks=reorder, zero_credit_edges=exhausted)
        if app_ready != (accepted-base < 32) or space != 32-(incoming-delivered):
            return fail("sliding window or advertised credit mismatch")
        if any(t-edge > 64 for edge in pending.values()):
            return fail("retry deadline", "QOS_FAIL")
        if tx_valid:
            if not control & 2:
                return fail("send without grant")
            n = base + (((tx >> 18 & 511)-base) % 512)
            if n >= accepted or tx != case["tx"][n]:
                return fail("unaccepted, stale or corrupted frame")
            fresh = n == sent
            if fresh:
                if not credits:
                    return fail("peer credit exhausted")
                sent += 1
                credits -= 1
            elif n not in pending or t-pending[n] < 8:
                return fail("early retry, duplicate or out-of-order send")
            else:
                worst = max(worst, t-pending[n])
                retries += 1
            pending[n] = t
            lost = fresh and case["loss"][n]
            if not lost or case["stale"]:
                feedback[t+(1 if t % 2 else 5)] = ((n & 511) ^ (256 if lost else 0), n, lost)
        exhausted += credits == 0
        parallel += bool(tx_valid and out)
        credits += ret
        owed -= ret
        accepted += int(app_ready and accepted < N)
        peak_tx = max(peak_tx, accepted-base)
        if reply and not reply[2]:
            n = reply[1]
            del pending[n]
            confirmed.add(n)
            reorder += n > base
            owed += 1
            while base in confirmed:
                base += 1
        if out:
            if not control & 1 or delivered == incoming or value != case["rx"][delivered] >> 8 & 1023:
                return fail("unsolicited, duplicate or incorrect delivery")
            delivered += 1
        if rx_ack != (rv and incoming < N and rx == case["rx"][incoming]):
            return fail("CRC, sequence or duplicate acknowledgment")
        pos += rv
        incoming += rx_ack
        peak_rx = max(peak_rx, incoming-delivered)
        t += 1
    return dict(status="QOS_FAIL", detail="missing done", work=0, cycles=len(events))
