"""A guided-only full trace must obey the original AV1 deadlines."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from intuiarch.contracts import t09

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"scripts/ihp"), *sys.path]):
    import review_restoration as review


class GuidedFrames(unittest.TestCase):
    def test_only_changes_mode(self):
        case = review.guided_frames()
        self.assertEqual(case, t09.make_case("switch", 0))
        before = t09.drive(case)
        self.assertEqual(review.drive(case), before.replace("m=((x>>(ru-s))+vg+p+f+KIND)%4;", "m=3;"))
        self.assertIn("m=3;", review.drive(case))
        self.assertIs(review.check.__code__, t09.check.__code__)
        self.assertIsNot(review.check.__globals__["reference"], t09.reference)

    def test_all_planes_and_real_deadline(self):
        case = review.guided_frames()
        restore = t09.restore
        modes = []

        def log(rows, choices, sub):
            modes.append(set(choices))
            return restore(rows, choices, sub)

        with patch.object(t09, "restore", side_effect=log):
            pixels = review.reference(case)
        self.assertEqual(modes, [{3}] * 18)
        self.assertEqual(len(pixels), t09._count(case))
        cycle = 0
        events = []
        for n, pixel in enumerate(pixels):
            first = True
            while True:
                events.append((int(first), pixel))
                first = False
                cycle += 1
                if t09.ready(case, cycle - 1, n):
                    break
        events.extend([(0, None)] * t09.GUARD)
        with patch.dict(review.check.__globals__, reference=lambda c: pixels):
            self.assertEqual(review.check(case, events)["status"], "PASS")
            self.assertEqual(review.check(case, events[:100])["status"], "QOS_FAIL")
            events[0] = (1, pixels[0] ^ 1)
            self.assertEqual(review.check(case, events)["status"], "BEHAVIOR_FAIL")
