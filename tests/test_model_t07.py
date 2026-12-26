"""Independent greedy service trace and negative controls for the 2x2 switch."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from intuiarch.model import stress
from intuiarch.contracts import t07


def switch(case, *, skip=(), count_packets=False):
    """Emit a work-conserving trace. Optional mutations exercise the checker."""
    packets = case["packets"]
    # Recompute eligibility directly from each ingress stream. Billing only
    # on retirement is equivalent at idle decisions, even through mid-packet stalls.
    arrived = [sum(map(len, packets[i % 2:i+1:2])) for i in range(32)]
    active = [None, None]
    completed = set()
    balance = [[0, 0], [0, 0]]
    credit = [8, 8]
    trace = []
    for c, control in enumerate(case["controls"]):
        live = {i for i in range(32) if c >= arrived[i]} - completed
        mark, words = 0, {}
        for p in (0, 1):
            if control & (8 << p):
                if active[p] is None and (c, p) not in skip:
                    candidates = []
                    for tenant in (0, 1):
                        ready = [i for i in live if (packets[i][0] & 0xa00) == 2048*tenant + 512*p]
                        if ready:
                            favored = [i for i in ready if bool(packets[i][0] & 1024) == bool(control & 1)]
                            rate = 1 if control & (2 << tenant) else 2
                            candidates.append((balance[p][tenant]*rate, min(favored or ready)))
                    if candidates:
                        _, head = min(candidates)
                        if credit[p] >= len(packets[head]):
                            credit[p] -= len(packets[head])
                            active[p] = (head, 0, len(live) >= 16)
                if active[p] is not None:
                    i, j, marked = active[p]
                    mark |= marked << p
                    words[p] = packets[i][j]
                    if j+1 == len(packets[i]):
                        completed.add(i)
                        tenant = int(bool(words[p] & 2048))
                        balance[p][tenant] += 1 if count_packets else len(packets[i])
                        active[p] = None
                    else:
                        active[p] = (i, j+1, marked)
            if c % 2 and credit[p] < 8:
                credit[p] += 1
        trace.append((0, mark, words))
        if len(completed) == 32:
            return trace + [(1, 0, {})] + [(0, 0, {})]*4
    raise AssertionError("greedy witness could not drain")


def paired():
    """All unit packets, eight pairs queued before release, then concurrent arrivals."""
    packets = [t07.packet(i, i % 2, 0, i % 2, [255-i]) for i in range(32)]
    controls = [0]*8 + [24]*(t07.LIMIT-8)
    return dict(family="migration", packets=packets, arrival=t07.arrivals(packets), controls=controls)


class TestSwitch(unittest.TestCase):
    def verify(self, case, trace):
        result = t07.check(case, trace)
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(t07.activity_window(trace), (0, result["cycles"]))
        self.assertEqual(result["work"], sum(map(len, case["packets"])))
        self.assertEqual(result["work"], sum(map(sum, result["tenant_bytes"])))
        self.assertGreater(result["parallel"], 0)
        self.assertLessEqual(result["p99"][1], 640)
        return result

    def reject(self, case, trace, reason, status="BEHAVIOR_FAIL"):
        result = t07.check(case, trace)
        self.assertEqual(result["status"], status, result)
        self.assertIn(reason, result["detail"])
        self.assertEqual(result["work"], 0)

    def test_basic(self):
        for seed in (0, 1, 123, 2**64-1):
            for family in t07.FAMILIES:
                case = t07.make_case(family, seed)
                self.assertEqual(case, t07.make_case(family, seed))
                result = self.verify(case, switch(case))
                if family == "incast":
                    self.assertEqual(result["peak"], 32)
                    self.assertLessEqual(result["incast_max_spread"], 16)
                elif family == "isolation":
                    self.assertGreater(result["isolated_beats"], 0)

    def test_random_structure_and_witness(self):
        shapes, stalls, changes = set(), set(), set()
        for seed in range(64):
            case = stress.stimulus("T07", "random_arbitration", seed)
            packets, controls = case["packets"], case["controls"]
            self.assertEqual(len(packets), 32)
            self.assertEqual(len(controls), t07.LIMIT)
            for i, words in enumerate(packets):
                self.assertIn(len(words), (1, 2, 4, 8))
                self.assertEqual(words[0] >> 12, i)
                self.assertEqual({w >> 9 for w in words}, {words[0] >> 9})
                self.assertEqual([w >> 8 & 1 for w in words], [0]*(len(words)-1)+[1])
            self.assertIn(sum(words[0] >> 9 & 1 for words in packets), range(2, 31))
            shapes.add(tuple((words[0] >> 9, len(words)) for words in packets))
            stalls.add(tuple(x >> 3 for x in controls[:32]))
            changes.add(tuple(c for c in range(1, 32) if (controls[c] ^ controls[c-1]) & 7))
            trace = switch(case)
            self.assertEqual(set(trace[1][2]), {0, 1})
            self.verify(case, trace)
        for features in (shapes, stalls, changes):
            self.assertGreater(len(features), 32)

    def test_arbitration_changes_on_every_eligible_edge(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts/ihp"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            from review_switch import dynamic_weights
        case = dynamic_weights()
        trace = switch(case)
        self.verify(case, trace)
        self.assertEqual([trace[c][2][0] >> 12 for c in range(16, 20)], [0, 1, 3, 2])
        trace[18][2][0] = case["packets"][2][0]
        self.reject(case, trace, "expected ID 3")

    def test_deferred_bias_and_blocked_heads(self):
        case = stress.stimulus("T07", "bias_churn", 0)
        self.assertEqual(switch(case)[1][2][0] >> 12, 0)
        trace = switch(case, skip={(1, 0)})
        self.verify(case, trace)
        self.assertEqual(trace[2][2][0] >> 12, 1)
        trace[2][2][0] = case["packets"][0][0]
        self.reject(case, trace, "expected ID 1")
        case = stress.stimulus("T07", "blocked_heads", 0)
        trace = switch(case)
        self.assertEqual(self.verify(case, trace)["isolated_beats"], 7)
        self.assertEqual(trace[9][2][1] >> 12, 2)
        self.assertTrue(all(0 not in lanes for _, _, lanes in trace[:16]))
        self.assertEqual(case["arrival"][6], 16)
        self.assertEqual(trace[16][2], {0: case["packets"][4][0], 1: case["packets"][2][-1]})
        trace[9][2][0] = case["packets"][0][0]
        self.reject(case, trace, "grant")

    def test_rank_is_bytes(self):
        case = t07.make_case("incast", 0)
        packets = [t07.packet(i, i % 2, 0, int(i >= 30), [i]*(8 if i == 0 else 1))
                   for i in range(32)]
        release = max(t07.arrivals(packets))+1
        case.update(packets=packets, arrival=t07.arrivals(packets),
                    controls=[0]*release+[24]*(t07.LIMIT-release))
        self.assertEqual(self.verify(case, switch(case))["incast_max_spread"], 16)
        self.reject(case, switch(case, count_packets=True), "expected ID 3")

    def test_mark_precedes_retirement_and_arrival(self):
        case = paired()
        trace = switch(case)
        self.verify(case, trace)
        self.assertEqual([mark for _, mark, _ in trace[8:18]], [3]*9 + [0])
        trace[16] = (0, 1, trace[16][2])
        self.reject(case, trace, "wrong congestion mark")
        early = paired()
        early["controls"][7] = 24
        trace = switch(early)
        self.verify(early, trace)
        self.assertEqual(trace[7][1], 0)

    def test_lock_mark_and_continuity_through_stall(self):
        case = paired()
        case["packets"][16] = t07.packet(16, 0, 0, 0, range(8))
        case["arrival"] = t07.arrivals(case["packets"])
        case["controls"][:42] = [0]*23 + [24]*8 + [0]*7 + [24, 16, 16, 25]
        trace = switch(case)
        self.verify(case, trace)
        remaining = (38, *range(41, 48))
        self.assertEqual([trace[c][2][0] & 255 for c in remaining], list(range(8)))
        # ID 16 starts with exactly 16 residents. Port 1 retires a packet,
        # so subsequent starts use a different congestion decision.
        self.assertEqual([row[1] for row in trace[38:48]], [3, 0, 0]+[1]*7)
        trace[41] = (0, trace[41][1] ^ 1, trace[41][2])
        self.reject(case, trace, "wrong congestion mark")
        trace[41] = (0, 0, {})
        self.reject(case, trace, "continuity")
        # When granted earlier, a shorter packet cannot bypass ID 16.
        case["controls"][31] = 24
        trace = switch(case)
        self.verify(case, trace)
        self.assertNotIn(0, trace[31][2])
        trace[31][2][0] = case["packets"][18][0]
        self.reject(case, trace, "token")

    def test_parallel_same_ingress_at_threshold(self):
        case = stress.stimulus("T07", "dual_boundary", 0)
        trace = switch(case)
        result = self.verify(case, trace)
        self.assertEqual(result["dual_retire_arrive"], 8)
        self.assertGreaterEqual(result["same_source"], 8)
        for c in range(8, 16):
            self.assertEqual(trace[c][1], 3)
            self.assertEqual({word >> 12 & 1 for word in trace[c][2].values()}, {c & 1})
        self.assertEqual([trace[c][1] for c in (16, 17)], [3, 0])
        trace[8][2][1] = case["packets"][1][0]
        self.reject(case, trace, "expected ID 2")

    def test_longest_converged_packets(self):
        case = t07.make_case("incast", 1)
        packets = [t07.packet(i, i % 2, 0, int(i >= 30), range(8)) for i in range(32)]
        case.update(packets=packets, arrival=t07.arrivals(packets),
                    controls=[0]*128+[26]*(t07.LIMIT-128))
        result = self.verify(case, switch(case))
        self.assertEqual(result["work"], 256)
        self.assertEqual(result["tenant_bytes"], [[120, 120], [8, 8]])

    def test_fifth_opportunity_and_token_exhaustion(self):
        case = paired()
        case["controls"][8:18] = [24, 0]*5
        postponed = {(c, p) for c in (8, 10, 12, 14) for p in (0, 1)}
        self.verify(case, switch(case, skip=postponed))
        self.reject(case, switch(case, skip=postponed | {(16, 0)}), "fifth", "QOS_FAIL")
        case = paired()
        trace = switch(case)
        self.assertEqual(trace[23][2], {})
        trace[23] = trace[24]
        self.reject(case, trace, "token")

    def test_payload_drain_and_parallelism(self):
        case = paired()
        trace = switch(case)
        self.reject(case, trace[:-1], "guard")
        self.reject(case, [(1, 0, {})]+[(0, 0, {})]*4, "premature")
        late = trace[:-5] + [(0, 0, {})]*(t07.LIMIT-len(trace)+4) + trace[-5:]
        self.assertEqual(self.verify(case, late)["cycles"], t07.LIMIT)
        self.reject(case, late[:-5]+[(0, 0, {})]+trace[-5:], "missing done", "QOS_FAIL")
        trace[8][2][1] ^= 1
        self.reject(case, trace, "expected ID")
        case["controls"] = [8 << (c%2) for c in range(t07.LIMIT)]
        self.reject(case, switch(case), "concurrent", "MECHANISM_FAIL")
        case["controls"] = [0]*650 + [24]*(t07.LIMIT-650)
        self.reject(case, switch(case), "P99", "QOS_FAIL")

    def test_unknown_and_noncanonical_output(self):
        for line in ("S 0 0 0 00000000x", "S 0 3 0 ffff", "S 0 1 2 000000001",
                     "S 0 0 0 000000001", "S 1 x 0 000000000"):
            with self.assertRaises(ValueError):
                t07.observe(line)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "Icarus required")
    def test_driver_observer_roundtrip(self):
        case = stress.stimulus("T07", "random_arbitration", 29)
        trace = switch(case)
        header = t07.SPEC[t07.SPEC.index("module "):t07.SPEC.index(");")+2]
        playback = [header.replace("output ", "output reg "), "integer c;",
                    "always @(posedge clk) if(rst) c<=0; else c<=c+1;",
                    "always @* begin case(c)"]
        for c, (done, mark, lanes) in enumerate(trace):
            send = sum(1 << p for p in lanes)
            data = sum(word << (17*p) for p, word in lanes.items())
            ports = done << 38 | send << 36 | mark << 34 | data
            playback.append(f"{c}: {{done,send,mark,egress}}=39'h{ports:x};")
        playback.append("default: {done,send,mark,egress}=0; endcase end endmodule")
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "test.sv").write_text("\n".join(playback)+"\n"+t07.drive(case))
            subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "test.sv"],
                           cwd=temp, check=True)
            output = subprocess.check_output(["vvp", "sim"], cwd=temp, text=True)
        self.assertEqual(t07.observe(output), trace)
        self.verify(case, trace)
