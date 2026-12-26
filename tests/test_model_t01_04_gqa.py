"""Public transaction witnesses for the 128-position Model GQA contract."""
from math import exp, sqrt
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from intuiarch.contracts.t02_04_bus import Tick, ready
from intuiarch.model.stress import stimulus
from intuiarch.contracts import t03

if __package__:
    from .t02_04_driver import Trace, bridge
else:
    from t02_04_driver import Trace, bridge


def enabled_rows(case, j):
    rom = case["rom"]
    rows = []
    for p in range(32):
        desc = rom.get(32+32*j+p, 0)
        for lane in range(4):
            if p*4+lane < rom[j] % 256 and desc >> (lane+8) & 1:
                rows.append((desc % 256)*4+lane)
    return rows


def vector(word):
    return [((word >> (8*d)) + 128) % 256-128 for d in range(8)]


def head(case, j, h, rows):
    # Direct unshifted exponential is safe over the bounded test range.
    # Decode both byte and event offsets independently of the FP64 oracle.
    q = vector(case["rom"][4+4*j+h])
    numerator = [0.0]*8
    denominator = 0.0
    for addr in rows:
        pair = case["mem"][addr] >> (128 if h >= 2 else 0)
        k, v = vector(pair), vector(pair >> 64)
        weight = exp(sum(x*y for x, y in zip(q, k))/sqrt(8))
        denominator += weight
        for i, z in enumerate(v):
            numerator[i] += weight*z
    quantized = [round(256*x/denominator) & 65535 for x in numerator]
    return j | h << 2 | sum(v << (4+16*d) for d, v in enumerate(quantized))


def schedule(case, reuse=False, reverse=False, serial=False, stale_only=False, depth=16):
    """A second legal traversal can share rows and reverse both heads and rows."""
    trace = Trace(case)
    rows = {j: enabled_rows(case, j) for j in range(4) if j in case["rom"]}
    if stale_only:
        # Place the cancellation halfway through the other ID's first
        # read. Only a canceled tag will overlap the replacement.
        other = next(j for j in range(2) if j+2 not in rows)
        old = 1-other
        trace.step((other, rows[other][0]))
        while len(trace.events) < 16:
            trace.step()
        trace.step((old, rows[old][0]))
        while other in trace.peer.pending:
            trace.step()
        trace.step((old+2, rows[old+2][0]))
    else:
        for j in rows:
            trace.step((j, rows[j][0]))
            if serial:
                trace.drain()
    trace.drain()
    cached = set()
    for i in sorted(range(2), reverse=reverse):
        j = i+2 if i+2 in rows else i
        for addr in rows[j][:0:-1] if reverse else rows[j][1:]:
            if reuse and addr in cached:
                continue
            tags = [k*4+j for k in range(depth)]
            while not ready(len(trace.events)) or all(t in trace.peer.pending for t in tags):
                trace.step()
            trace.step((next(t for t in tags if t not in trace.peer.pending), addr))
        trace.drain()
        cached.update(rows[j])
        for h in sorted(range(4), reverse=reverse):
            trace.step(event=head(case, j, h, rows[j]))
    return trace.finish()


class PagedDecode(unittest.TestCase):
    def passed(self, case, events):
        result = t03.check(case, events)
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual((result["work"], result["concurrent"]), (2, 2))
        self.assertLessEqual(result["p99"], t03.DEADLINE)
        self.assertTrue(8 <= result["max_inflight"] <= 16)
        self.assertLess(result["max_error"], .002)
        self.assertEqual(t03.activity_window(events), (0, result["cycles"]))
        return result

    def test_traversal_and_resident_reuse(self):
        for family in t03.FAMILIES:
            for seed in range(4):
                case = t03.make_case(family, seed)
                self.assertEqual(case, t03.make_case(family, seed))
                rows = [enabled_rows(case, j) for j in range(2)]
                regular = self.passed(case, schedule(case))
                alternative = self.passed(case, schedule(case, reuse=True, reverse=True))
                if family == "mixed":
                    dense = next(j for j in range(2) if len(rows[j]) == 128)
                    self.assertEqual(len(set(a//4 for a in rows[dense])), 32)
                    self.assertEqual(regular["external_bytes"][str(dense)], 4096)
                if family == "shared":
                    self.assertLess(alternative["reads"], regular["reads"])
                    # Both position-zero reads are mandatory even for a shared page.
                    self.assertEqual(alternative["reads"], 1+len(set(rows[0]+rows[1])))
                if family == "continuous":
                    for j in range(2):
                        if case["rom"][j] & 256:
                            self.assertEqual(regular["external_bytes"][str(j)], 32)

    def test_forbidden_rows_and_duplicate_reads(self):
        cases = (t03.make_case("mixed", seed) for seed in range(128))
        case = next(c for c in cases if 1 in (c["rom"][0], c["rom"][1]))
        short = next(j for j in range(2) if case["rom"][j] == 1)
        addr = enabled_rows(case, short)[0]
        self.assertEqual(case["rom"][32+32*short] >> 8, 15)
        self.assertEqual(case["mem"][addr+1], int.from_bytes(bytes([127])*32, "little"))
        trace = Trace(case)
        trace.step((short, addr+1))
        self.assertIn("illegal", t03.check(case, trace.events)["detail"])
        trace = Trace(case)
        trace.step((short, addr))
        trace.step((4+short, addr))
        self.assertIn("repeated", t03.check(case, trace.events)["detail"])
        trace = Trace(case)
        trace.step((short, addr))
        while len(trace.events) < 32:
            trace.step()
        trace.step(event=short)
        self.assertIn("incomplete memory", t03.check(case, trace.events)["detail"])

    def test_same_generation_depth_is_independent_of_two_way_overlap(self):
        for family in t03.FAMILIES:
            case = t03.make_case(family, 0)
            shallow = t03.check(case, schedule(case, depth=7))
            self.assertEqual(shallow["status"], "MECHANISM_FAIL")
            self.assertIn("same-session", shallow["detail"])
            self.assertEqual(self.passed(case, schedule(case, depth=8))["max_inflight"], 8)

    def test_full_length_and_slow_burst_in_every_family(self):
        for family in t03.FAMILIES:
            for seed in range(16):
                case = t03.make_case(family, seed)
                rom = case["rom"]
                j = next(j for j in range(4) if rom.get(j) == 128)
                pages = [rom[32+32*j+p] for p in range(32)]
                self.assertEqual(len({d & 255 for d in pages}), 32)
                self.assertTrue(all(d >> 8 == 15 for d in pages[:3]))
                self.assertTrue(all(case["delay"][a] == 32 for a in enabled_rows(case, j)[:12]))
                self.assertTrue(pages[-1] & (1 << 11))

    def test_real_overlap_and_generation(self):
        case = t03.make_case("mixed", 0)
        result = t03.check(case, schedule(case, serial=True))
        self.assertEqual(result["status"], "MECHANISM_FAIL")
        cases = (t03.make_case("continuous", i) for i in range(32))
        single = next(c for c in cases if (2 in c["rom"]) != (3 in c["rom"]))
        stale = t03.check(single, schedule(single, stale_only=True))
        self.assertIn("missing two-way live concurrency", stale["detail"])
        case = t03.make_case("continuous", 0)
        canceled = next(j for j in range(2) if case["rom"][j] & 256)
        trace = Trace(case)
        trace.step((canceled, enabled_rows(case, canceled)[0]))
        # A replacement on the same edge as the stale reply is too late.
        while len(trace.events) < 32:
            trace.step()
        trace.step((canceled+2, enabled_rows(case, canceled+2)[0]))
        self.assertEqual(t03.check(case, trace.events)["status"], "MECHANISM_FAIL")
        good = schedule(case)
        i = next(i for i, tick in enumerate(good) if tick.event is not None)
        for payload, reason in ((canceled, "stale"), (1 << 132, "width")):
            trace = good.copy()
            trace[i] = trace[i]._replace(event=payload)
            self.assertIn(reason, t03.check(case, trace)["detail"])

    def test_latency_and_drain_boundaries(self):
        case = t03.make_case("mixed", 0)
        events = schedule(case)
        i = max(i for i, tick in enumerate(events) if tick.event is not None)
        edge = events[:i]+[Tick()]*(t03.DEADLINE-1-i)+events[i:]
        self.assertEqual(self.passed(case, edge)["p99"], t03.DEADLINE)
        self.assertEqual(t03.check(case, edge[:i]+[Tick()]+edge[i:])["status"], "QOS_FAIL")
        final = edge[:-4]+[Tick()]*(t03.LIMIT-t03.DEADLINE-1)+edge[-4:]
        self.assertEqual(self.passed(case, final)["cycles"], t03.LIMIT)
        late = final[:-4]+[Tick()]+final[-4:]
        self.assertEqual(t03.check(case, late)["status"], "QOS_FAIL")

    def test_small_tail_and_rms(self):
        case = stimulus("T03", "small_weight_tail", 0)
        self.assertEqual(case, stimulus("T03", "small_weight_tail", 7))
        j = next(j for j in range(2) if len(enabled_rows(case, j)) == 128)
        mass = 127*exp(-22/sqrt(8))
        expected = 32*mass/(1+mass)
        self.assertGreater(expected, .25+.02*expected)
        self.assertAlmostEqual(t03.reference(case, j, 0)[0], expected)
        self.assertAlmostEqual(t03.reference(case, j, 2)[7], -expected)
        events = schedule(case)
        self.passed(case, events)
        i = next(i for i, row in enumerate(events) if row.event is not None and row.event & 15 == j)
        events[i] = Tick(event=j)
        self.assertIn("component 0 error", t03.check(case, events)["detail"])
        # A 0.2 error in every lane passes component bounds and fails RMS.
        shifted = round(256*(expected+.2))
        events[i] = Tick(event=j | sum(shifted << (4+16*d) for d in range(8)))
        self.assertIn("RMS", t03.check(case, events)["detail"])

    def test_sparse_random_structure(self):
        slots, cancellations, layouts = set(), set(), set()
        for seed in range(32):
            case = stimulus("T03", "random_sparse_pages", seed)
            self.assertEqual(case, stimulus("T03", "random_sparse_pages", seed))
            rom = case["rom"]
            cancellations.add(tuple(j for j in range(2) if rom[j] & 256))
            candidates = [j for j in (2, 3) if rom.get(j) == 128]
            j = next(j for j in candidates if {rom[32+32*j+p] >> 8 & 9 for p in range(4, 8)}
                     == {0, 1, 8, 9} and any(rom[32+32*j+p] < 256 for p in range(4, 8)))
            slots.add(j)
            masks = tuple(rom[32+32*j+p] >> 8 for p in range(32))
            layouts.add(masks)
            rows = enabled_rows(case, j)
            self.assertEqual(rows, list(t03.addresses(case, j)))
            self.assertEqual(sum(mask.bit_count() for mask in masks), len(set(rows)))
            row = self.passed(case, schedule(case, reverse=bool(seed % 2)))
            self.assertEqual(row["external_bytes"][str(j-2)], 32)
        self.assertEqual(slots, {2, 3})
        self.assertEqual(cancellations, {(0,), (1,), (0, 1)})
        self.assertGreater(len(layouts), 24)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_peer_round_trip(self):
        case = stimulus("T03", "random_sparse_pages", 2)
        events = schedule(case, reverse=True)
        decoded = bridge(t03, case, events)
        self.assertEqual(decoded, events)
        self.passed(case, decoded)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_full_width_last_position(self):
        case = t03.make_case("mixed", 0)
        dense = next(j for j in range(2) if case["rom"][j] == 128)
        address = enabled_rows(case, dense)[-1]
        header = t03.SPEC[t03.SPEC.index("module paged_gqa("):t03.SPEC.index(");")+2]
        probe = header+f"""
          reg issued, stop;
          always @(posedge clk) begin
            if (rst) issued<=0;
            else if (ready) issued<=1;
            stop<=!rst && resp_valid;
          end
          assign cfg_addr={32+32*dense+31};
          assign addr={{6'd0,cfg_data[7:0],2'b11}};
          assign tag={dense};
          assign read_valid=!issued;
          assign event_valid=resp_valid;
          assign event_data=(resp_data==256'h{case["mem"][address]:x});
          assign done=stop;
        endmodule
        """
        with TemporaryDirectory() as tmp:
            Path(tmp, "tb.sv").write_text(probe+t03.drive(case))
            subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "tb.sv"],
                           cwd=tmp, check=True, timeout=20)
            output = subprocess.check_output(["vvp", "sim"], cwd=tmp, text=True, timeout=20)
        ticks = t03.observe(output)
        self.assertEqual(ticks[0].read, (dense, address))
        self.assertEqual(ticks[case["delay"][address]].event, 1)
        self.assertEqual(t03.check(case, ticks)["work"], 0)
