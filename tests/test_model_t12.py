"""Independent incremental order accounting for the two-feed contract."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from intuiarch.contracts import t12
from intuiarch.interface import ports


def book_events(case, delay=0, dual=True):
    """Capture the wires, maintain per-price deltas, and scan prices in order."""
    lanes = case["lanes"]
    keys = sorted({msg[:2] for lane in lanes for _, msg in lane})
    received, orders, totals = {}, {}, {}

    def change(sym, side, price, amount):
        key = sym, side, price
        totals[key] = totals.get(key, 0) + amount
        assert 0 <= totals[key] <= 256*31

    def depth(sym, side):
        result = count = 0
        for price in range(1, 8) if side else range(7, 0, -1):
            amount = totals.get((sym, side, price), 0)
            if amount and count < 5:
                result |= (price*8192 + amount) << (16*count)
                count += 1
        return result

    pos = [0, 0]
    cursor = 0
    events = []
    held = None
    for cycle in range(t12.LIMIT):
        take = 0
        for i, lane in enumerate(lanes):
            if pos[i] == len(lane) or (take and not dual):
                continue
            tick, msg = lane[pos[i]]
            if tick <= cycle:
                received.setdefault(msg[:2], (cycle+delay, msg))
                pos[i] += 1
                take |= 1 << i
        if held is None and cursor < len(keys) and keys[cursor] in received:
            ready, msg = received[keys[cursor]]
            if cycle >= ready:
                cursor += 1
                gen, seq, op, oid, new, sym, side, price, qty = msg
                if op == 5:
                    orders.clear()
                    totals.clear()
                if op in (1, 2, 3, 4):
                    prev_sym, prev_side, old, amount = orders.pop(oid)
                    assert (prev_sym, prev_side) == (sym, side)
                    remove = qty if op in (1, 2) else amount
                    assert 0 < remove <= amount
                    change(sym, side, old, -remove)
                    if remove < amount:
                        orders[oid] = (sym, side, old, amount-remove)
                if op in (0, 4, 6):
                    target = new if op == 4 else oid
                    assert target not in orders
                    orders[target] = (sym, side, price, qty)
                    change(sym, side, price, qty)
                if op < 5:
                    held = (gen, seq, sym, depth(sym, 0), depth(sym, 1))
        events.append((take, 0, held))
        if cycle % 13 != 8:
            held = None
        if held is None and cursor == len(keys) and pos == list(map(len, lanes)):
            return events + [(0, 1, None)] + [(0, 0, None)] * 4
    raise AssertionError("witness failed to drain")


class ModelOrderBook(unittest.TestCase):
    def verify(self, case):
        for lane in case["lanes"]:
            ticks = [tick for tick, _ in lane]
            self.assertEqual(ticks, sorted(set(ticks)))
            for cycle, msg in lane:
                self.assertLess(cycle % 64, 16)
                self.assertTrue(all(0 <= x < (1 << w)
                                    for x, w in zip(msg, t12._WIDTHS, strict=True)))
        events = book_events(case)
        result = t12.check(case, events)
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["work"], 1024)
        self.assertEqual(t12.activity_window(events), (0, result["cycles"]))
        self.assertGreater(result["dual_captures"], 0)
        self.assertGreater(result["duplicates"], 0)
        published = [p for i, (_, _, p) in enumerate(events) if p and i % 13 != 8]
        self.assertEqual(published, list(t12.reference(case).values()))
        return events, result, published

    def test_two_lane_capture_is_possible(self):
        # A trace with only alternating, non-overlapping feeds could not
        # demonstrate the dual capture mechanism within the capture bound.
        cases = [t12.make_case(family, 0) for family in t12.FAMILIES]
        cases.append(t12.stress_case("hot_chain", 0))
        cases.extend(t12.stress_case("random_recovery", seed) for seed in range(32))
        for case in cases:
            for lane in case["lanes"]:
                ticks = {tick for tick, _ in lane}
                self.assertTrue(set(range(0, max(ticks)+1, t12.PERIOD)) <= ticks)
            self.assertEqual(case["lanes"][0][0][0], case["lanes"][1][0][0])

    def test_pins_and_four_families(self):
        interface = ports(t12)
        self.assertEqual(interface["msg_b"], ("input", 42))
        self.assertEqual(interface["asks"], ("output", 80))
        for family in t12.FAMILIES:
            for seed in (0, 1, 53):
                case = t12.make_case(family, seed)
                self.assertEqual(case, t12.make_case(family, seed))
                events, result, pubs = self.verify(case)
                if family == "many_symbols":
                    self.assertEqual(result["gap_events"], 0)
                    # Both sides are full. The next prices must be omitted.
                    _, _, _, bids, asks = pubs[255]
                    self.assertEqual([(bids >> (16*i+13)) & 7 for i in range(5)], [7, 6, 5, 4, 3])
                    self.assertEqual([(asks >> (16*i+13)) & 7 for i in range(5)], [1, 2, 3, 4, 5])
                if family in ("snapshot", "retransmit"):
                    self.assertGreater(result["gap_events"], 0)
                i = next(i for i, (_, _, pub) in enumerate(events) if pub)
                take, done, p = events[i]
                events[i] = (take, done, (*p[:-1], p[-1] ^ 1))
                self.assertEqual(t12.check(case, events)["status"], "BEHAVIOR_FAIL")

    def test_maximum_level_and_long_dependency(self):
        events, result, pubs = self.verify(t12.stress_case("hot_chain", 0))
        self.assertEqual(result["duplicates"], 1024)
        for seq, pub in enumerate(pubs):
            qty = min(seq+1, 256)*31 - max(0, seq+1-256)
            self.assertEqual(pub, (0, seq, 7, (7 << 13) | qty, 0))
        i = next(i for i, (_, _, p) in enumerate(events) if p and p[1] == 255)
        take, done, p = events[i]
        events[i] = (take, done, (*p[:3], p[3] ^ (1 << 12), 0))
        self.assertEqual(t12.check(t12.stress_case("hot_chain", 0), events)["status"],
                         "BEHAVIOR_FAIL")

    def test_snapshot_recovery_with_stale_and_silent_messages(self):
        updates, schedules = set(), set()
        for seed in range(8):
            case = t12.stress_case("random_recovery", seed)
            events, result, pubs = self.verify(case)
            source, first = t12._source(case)
            self.assertEqual(sorted(source), [(0, i) for i in range(384)]
                             + [(1, i) for i in range(897)])
            self.assertEqual(source[1, 0][2], t12.RESET)
            loads = [source[1, i] for i in range(1, 257)]
            self.assertEqual({p[3] for p in loads if p[2] == t12.LOAD}, set(range(256)))
            self.assertTrue(any(p[0] == 0 and t > first[1, 0]
                                for lane in case["lanes"] for t, p in lane))
            self.assertGreater(result["gap_events"], 0)
            self.assertEqual([p[:2] for p in pubs[383:385]], [(0, 383), (1, 257)])
            ops = tuple(source[1, i][2] for i in range(257, 897))
            self.assertEqual(set(ops), set(range(5)))
            updates.add(ops)
            schedules.add(tuple(first[1, i] for i in range(257, 897)))
            i = next(i for i, (_, _, p) in enumerate(events) if p and p[0])
            take, done, p = events[i]
            events[i] = (take, done, (1, 256, *p[2:]))
            self.assertEqual(t12.check(case, events)["status"], "BEHAVIOR_FAIL")
        self.assertEqual((len(updates), len(schedules)), (8, 8))

    def test_transfer_stability_prefix_throughput_and_dual_requirement(self):
        case = t12.make_case("retransmit", 99)
        events = book_events(case)
        early = list(events)
        early[0] = (early[0][0], 0, t12.reference(case)[0, 0])
        self.assertIn("prefix", t12.check(case, early)["detail"])
        i = next(i for i, (_, _, p) in enumerate(events) if p and i % 13 == 8)
        events[i+1] = (events[i+1][0], 0, None)
        self.assertIn("stall", t12.check(case, events)["detail"])
        self.assertEqual(t12.check(case, book_events(case, delay=150))["status"], "QOS_FAIL")
        self.assertEqual(t12.check(case, book_events(case, delay=24))["status"], "PASS")
        self.assertIn("capture timeout", t12.check(case, [(0, 0, None)] * 35)["detail"])
        self.assertEqual(t12.check(case, book_events(case, dual=False))["status"],
                         "MECHANISM_FAIL")
        for line in ("D 0 x 0 0 0", "D 0 0 0 1 " + "f"*44, "D 0 0 0 1 " + "0"*45, "D 0 0 0 0 1"):
            with self.assertRaises(ValueError):
                t12.observe(line)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "requires Icarus")
    def test_driver_captures_on_schedule_and_rejects_empty_completion(self):
        case = t12.make_case("snapshot", 91)
        source = t12.SPEC[t12.SPEC.index("module "):t12.SPEC.index(");")+2] + """
          reg [1:0] seen;
          always @(posedge clk) if(rst || done) seen<=0; else seen<=seen|last;
          assign in_ready=3; assign publish=0; assign done=&seen;
          endmodule"""
        with TemporaryDirectory() as folder:
            Path(folder, "test.sv").write_text(source + t12.drive(case))
            subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "test.sv"],
                           cwd=folder, check=True, timeout=20)
            text = subprocess.check_output(["vvp", "-n", "sim"], cwd=folder,
                                           text=True, timeout=20)
        events = t12.observe(text)
        for lane in (0, 1):
            got = [i for i, (take, _, _) in enumerate(events) if take & (1 << lane)]
            self.assertEqual(got, [t for t, _ in case["lanes"][lane]])
        self.assertIn("early", t12.check(case, events)["detail"])
