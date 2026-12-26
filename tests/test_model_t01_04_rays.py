import shutil
import unittest

from intuiarch.contracts import t04
if __package__:
    from .t02_04_driver import Trace, bridge
else:
    from t02_04_driver import Trace, bridge


def schedule(case, reverse=False, speculative=False):
    """Legal traces using either tie break and order of ray admission."""
    trace = Trace(case)
    order = list(range(16))
    if reverse:
        order.reverse()
    for r in order:
        trace.step((r, 0))
    trace.drain()
    for r in [task for i in order for task in (i, i+16)]:
        if r >= 16:
            trace.step((r, 0))
            trace.drain()
        o, d, limit, any_hit = t04._ray(case, r)
        hits = t04.reference(case, r)
        best = min(hits.values(), default=limit)
        eligible = sorted(i for i, t in hits.items() if t == best or any_hit)
        stack = [(0, o, d)]
        while stack:
            addr, origin, direction = stack.pop()
            if addr:
                trace.step((r, addr))
                trace.drain()
            word = case["mem"][addr]
            kind = word & 255
            if kind == 1:
                angle = -((word >> 16) & 3)
                stack.append((word >> 8 & 255,
                              t04._turn(t04._sub(origin, t04._vec(word, 24)), angle),
                              t04._turn(direction, angle)))
            if kind == 0:
                for k in [24, 120]:
                    child = word >> (8 if k == 24 else 16) & 255
                    entry = t04._entry(origin, direction, limit, t04._vec(word, k), t04._vec(word, k+48))
                    if entry is not None and (entry <= best or any_hit or (speculative and r == 0)):
                        stack.append((child, origin, direction))
        event = r
        if hits:
            ident = eligible[-1 if reverse else 0]
            t = hits[ident]
            event |= 32 | ident << 6 | t.numerator << 14 | t.denominator << 46
        trace.step(event=event)
    return trace.finish()


class Rays(unittest.TestCase):
    def test_families(self):
        for family in t04.FAMILIES:
            case = t04.make_case(family, 12345)
            self.assertEqual(case, t04.make_case(family, 12345))
            for reverse in (False, True):
                rows = schedule(case, reverse)
                result = t04.check(case, rows)
                self.assertEqual(result["status"], "PASS", result)
                self.assertEqual(result["work"], 32)
                self.assertEqual(result["pruned"], 1)

    def test_boundaries(self):
        case = t04.make_case("scatter", 42)
        hits = sorted(t04.reference(case, 0).values())
        self.assertEqual(hits[0], hits[1])  # shared edge
        self.assertGreater(hits[-1], hits[0])
        self.assertFalse(t04.reference(case, 1))  # parallel
        self.assertEqual(min(t04.reference(case, 3).values()), 1)  # inclusive near clip
        self.assertEqual(t04._entry((0, 0, 5), (0, 0, -1), 8, (0, 0, 1), (1, 1, 1)), 4)

    def test_bad_queries(self):
        case = t04.make_case("primary", 4)
        events = schedule(case)
        i = next(i for i, t in enumerate(events) if t.event is not None)
        for change, detail in [(dict(event=events[i].event ^ 16384), "distance"),
                               (dict(event=0), "hit mismatch"),
                               (dict(event=None), "slot still active")]:
            broken = events.copy()
            broken[i] = broken[i]._replace(**change)
            self.assertIn(detail, t04.check(case, broken)["detail"])
        self.assertEqual(t04.check(case, schedule(case, speculative=True))["status"], "MECHANISM_FAIL")
        events[0] = events[0]._replace(read=(0, case["mem"][0] >> 8 & 255))
        self.assertIn("parentless", t04.check(case, events)["detail"])

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_bridge(self):
        case = t04.make_case("shadow", 44)
        events = schedule(case)
        self.assertEqual(events, bridge(t04, case, events))
