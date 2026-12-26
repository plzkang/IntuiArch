"""Exercise public stress inputs with legal software transactions and negative controls."""
import math
import unittest
from fractions import Fraction

from intuiarch.model.stress_01_04 import make_case, PROFILES
from intuiarch.contracts import t01, t02, t03, t04

if __package__:
    from . import test_model_t01_04_rv as rv, test_model_t01_04_simt as simt
    from . import test_model_t01_04_gqa as gqa, test_model_t01_04_rays as rays
else:
    import test_model_t01_04_rv as rv
    import test_model_t01_04_simt as simt
    import test_model_t01_04_gqa as gqa
    import test_model_t01_04_rays as rays


def rv_schedule(case):
    # Keep the published peer timings, fetch and retirement sequence. Report
    # independent loads on their returns, then execute the dependent SDs and LD.
    steps = {s["commit"][0]: s for s in t01.reference(case)}
    rows = rv.trace(case)
    rescheduled = set(range(8, 32, 4)) | set(range(40, 73, 4))
    for row in rows:
        row["execute"] = [e for e in row["execute"] if e[0] not in rescheduled]
        if row["cycle"] < 97 and row["response"]:
            tag = row["response"][0]
            row["execute"].append(steps[4+4*tag]["execute"])
    for i in range(9):
        rows[59+i]["execute"].append(steps[40+4*i]["execute"])
    return rows


def topology(test, case):
    """Reconstruct the world geometry, checking packed pointers, boxes and IDs."""
    seen, triangles = set(), {}

    def visit(addr, depth, transform=None):
        test.assertLessEqual(depth, 24)
        test.assertNotIn(addr, seen)
        seen.add(addr)
        word = case["mem"][addr]
        kind, child = word & 255, (word >> 8) & 255
        if kind == 1:
            test.assertIsNone(transform)
            angle, offset = (word >> 16) & 3, t04._vec(word, 24)
            shape, points = visit(child, depth+1, (angle, offset))
            return "I" + shape, [t04._add(t04._turn(p, angle), offset) for p in points]
        if kind == 2:
            test.assertIsNotNone(transform)
            angle, offset = transform
            local = tuple(t04._vec(word, k) for k in (24, 72, 120))
            world = tuple(t04._add(t04._turn(v, angle), offset) for v in local)
            test.assertTrue(child and child not in triangles)
            triangles[child] = world
            return "T", local
        test.assertEqual(kind, 0)
        shapes, points = [], []
        for ptr, start in [(child, 24), (word >> 16 & 255, 120)]:
            shape, vertices = visit(ptr, depth+1, transform)
            test.assertEqual(t04._vec(word, start), tuple(map(min, zip(*vertices))))
            test.assertEqual(t04._vec(word, start+48), tuple(map(max, zip(*vertices))))
            points.extend(vertices)
            shapes.append(shape)
        return "(" + "".join(sorted(shapes)) + ")", points

    shape, _ = visit(0, 1)
    test.assertEqual(triangles, case["triangles"])
    test.assertEqual(seen, set(case["mem"]))
    return shape


class Stress(unittest.TestCase):
    def passed(self, module, case, rows, work):
        report = module.check(case, rows)
        self.assertEqual(report["status"], "PASS", report)
        self.assertEqual(report["work"], work)
        return report

    def test_inputs(self):
        for task, profiles in PROFILES.items():
            for name, family in profiles.items():
                case = make_case(task, name, 7)
                self.assertEqual(case["family"], family)
                self.assertEqual(case, make_case(task, name, 7))
                if not name.startswith("random_"):
                    self.assertEqual(case, dict(make_case(task, name, 0), seed=7))

    def test_rv_forward_and_dependencies(self):
        graphs, destinations = set(), set()
        for name in PROFILES["T01"]:
            for seed in range(6 if name.startswith("random_") else 1):
                case = make_case("T01", name, seed)
                steps = {s["commit"][0]: s for s in t01.reference(case)}
                sds = [steps[p] for p in range(40, 72, 4)]
                self.assertEqual({d for s in sds for d in s["deps"]}, set(range(8, 40, 4)))
                self.assertEqual(steps[72]["read"], sds[0]["write"][0])
                self.assertEqual(steps[72]["commit"][2], sds[0]["write"][2])
                rows = rv_schedule(case)
                report = self.passed(t01, case, rows, 8)
                self.assertTrue(all(report["evidence"].values()))
                if name == "wide_forward":
                    self.assertEqual(steps[72]["commit"][2], 0x8000000000000001)
                    rows[67]["execute"] = [[72, 128, 1]]
                    self.assertIn("execution mismatch PC 72", t01.check(case, rows)["detail"])
                else:
                    graphs.add(tuple(tuple(s["deps"]) for s in sds))
                    destinations.add(tuple(s["write"][0] for s in sds))
        self.assertGreater(len(graphs), 1)
        self.assertGreater(len(destinations), 1)

    def test_simt_matched_pair(self):
        mul, xor = [make_case("T02", name+"_before_ready", 0) for name in ("mul", "xor")]
        changed = {a for a in mul["rom"] if mul["rom"][a] != xor["rom"][a]}
        self.assertEqual(changed, {256*w+1 for w in (5, 6, 7)})
        self.assertEqual(dict(mul, rom=xor["rom"]), xor)
        for addr in changed:
            self.assertEqual(mul["rom"][addr] ^ xor["rom"][addr], 12 ^ 1)
        for case in (mul, xor):
            for reverse in (False, True):
                report = self.passed(t02, case, simt.schedule(case, reverse), 2)
                self.assertTrue(report["reversed_dma"])
            # Retain computation overlap on COPY 1 and later generations,
            # but wait for COPY 0 before COPY 1 in both blocks.
            trace = simt.Trace(case)
            for row in simt.schedule(case):
                if row.event is None:
                    continue
                w, pc = row.event & 7, (row.event >> 3) & 255
                insn = case["rom"][256*w+pc]
                if insn & 15 == 7:
                    trace.drain()
                trace.step(row.read, row.event)
                if row.read and insn >> 12 == 0:
                    trace.drain()
            bad = t02.check(case, trace.finish())
            self.assertEqual(bad["status"], "MECHANISM_FAIL")
            self.assertIn("no reversed DMA", bad["detail"])

    def test_warp_schedules(self):
        barriers, strides = set(), set()
        for seed in range(6):
            case = make_case("T02", "random_warps", seed)
            barriers.add(tuple(pc for pc, op in case["rom"].items() if op & 15 in (6, 7, 8)))
            strides.update(v >> 4 & 255 for v in case["rom"].values() if v & 15 == 9)
            report = self.passed(t02, case, simt.schedule(case, reverse=seed % 2), 2)
            self.assertEqual((report["reads"], report["barriers"], report["writes"]), (24, 48, 96))
            self.assertTrue(report["reversed_dma"])
        self.assertGreater(len(barriers), 1)
        self.assertEqual(strides, set(range(1, 9)))

    def test_forks_and_clipping(self):
        shapes = set()
        for name in PROFILES["T04"]:
            for seed in range(6 if name.startswith("random_") else 1):
                case = make_case("T04", name, seed)
                self.assertEqual(len(case["mem"]), 35)
                shape = topology(self, case)
                target = t04._ray(case, 1)[2]
                self.assertEqual(sorted(t04.reference(case, 0).values()), [target, 60])
                self.assertEqual(list(t04.reference(case, 1).values()), [target])
                self.assertFalse(t04.reference(case, 2))
                self.assertEqual(min(t04.reference(case, 3).values()), 1)
                self.assertEqual(min(t04.reference(case, 4).values()), Fraction(target, 4))
                rows = rays.schedule(case, reverse=seed % 2)
                self.assertEqual(sum(1 for row in rows if row.read and row.read[0] == 0), 33)
                report = self.passed(t04, case, rows, 32)
                self.assertEqual(report["pruned"], 1)
                self.assertLessEqual(report["max_reads"], 36)
                if name == "deep_forks":
                    self.assertEqual(target, 23)
                    bad = t04.check(case, rays.schedule(case, speculative=True))
                    self.assertIn("far subtree", bad["detail"])
                else:
                    shapes.add(shape)
        self.assertGreater(len(shapes), 1)
