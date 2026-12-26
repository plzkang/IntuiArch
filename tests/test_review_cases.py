"""Additional legal stimuli are independent of the sealed solver trial matrix."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts/ihp"))
import review_cases as review
sys.path.pop(0)


class ReviewInputs(unittest.TestCase):
    def test_zero_store_must_supply_the_load(self):
        case = review.zero_store()
        retired = {row["commit"][0]:row for row in review.t01.reference(case)}
        self.assertEqual(tuple(retired[40]["write"]), (128,255,0))
        self.assertEqual(retired[72]["execute"], [72,128,0])
        self.assertTrue(case["words"][16])

    def test_both_warps_reach_ready_at_full_mask(self):
        case = review.nested_ready()
        for warp in (0,1):
            stack = []
            mask = 255
            depth = 0
            reg = 0
            for pc in range(256):
                inst = case["rom"][warp*256+pc]
                op = inst & 15
                imm = (inst >> 4) & 255
                if op == 0:
                    reg = (reg+imm) & 255
                elif op == 2:
                    stack.append(mask)
                    depth = max(depth,len(stack))
                    if not reg & imm:
                        mask = 0
                elif op == 4:
                    mask = stack.pop()
                elif op == 7:
                    self.assertEqual(mask,255)
                    self.assertEqual((len(stack),depth), (1,1) if warp == 0 else (0,2))
                    break
            else:
                self.fail("missing first READY")

    def test_book_round_trip_and_dedup(self):
        case = review.alternating_symbols()
        self.assertEqual(case,review.alternating_symbols())
        self.assertEqual(case["lanes"][0],case["lanes"][1])
        ref = review.t12.reference(case)
        self.assertEqual(len(ref),1024)
        for i in range(256):
            _, _, sym, bids, asks = ref[0,i]
            self.assertEqual(sym,7*(i%2))
            self.assertEqual(bids >> 13,1)
            self.assertEqual(asks,0)
