"""Paired command histories for the supplementary two-bank T05 review."""
from pathlib import Path
import sys
import unittest

from intuiarch.contracts import _hbm as pins
from intuiarch.contracts import t05

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts/ihp"))
import review_refresh as review
sys.path.pop(0)


def commands(trace, delay_second_bank=False):
    """Move only the first bank-1 transfer across PRE/REF of bank 0."""
    requests = trace["requests"]
    start = requests[-1]["arrival"] + 1
    split = next(r["id"] for r in requests if r["fence"])
    pivot = start + 4 + split
    done = start + 75
    log = [(pins.NOP, 0, 0, 0)] * (done + 1 + pins.TAIL)
    for base in ([0, 180] if start >= 255 else [0]):
        for bank in range(16):
            log[base+bank] = (pins.REF, bank << 8, 0, 0)
    log[start] = (pins.ACT, 0, 0, 0)
    log[start+2] = (pins.ACT, 256, 0, 0)
    for i, request in enumerate(requests):
        late = i > split or (i == split and delay_second_bank)
        log[start+4+i+4*late] = (pins.RD, request["addr"], i, 0)
    log[pivot+1] = (pins.PRE, 0, 0, 0)
    log[pivot+3] = (pins.REF, 0, 0, 0)
    log[start+73] = (pins.PRE, 256, 0, 0)
    log[done] = (pins.DONE, 0, 0, 0)
    return log


class RefreshOverlap(unittest.TestCase):
    def test_fixed_input(self):
        case = review.refresh_overlap()
        self.assertEqual(case, review.refresh_overlap(29))
        self.assertEqual(len(case["runs"]), 2)
        for sparse, trace in enumerate(case["runs"]):
            rows = trace["requests"]
            self.assertEqual([r["id"] for r in rows], list(range(64)))
            self.assertEqual([r["addr"] for r in rows], [0]*29 + [256]*35)
            self.assertEqual([r["id"] for r in rows if r["fence"]], [29])
            self.assertEqual([r["tenant"] for r in rows], list(range(4))*16)
            self.assertEqual([r["arrival"] for r in rows],
                             [3*i+12*(i//8) if sparse else i for i in range(64)])
            self.assertFalse(any(r["wr"] for r in rows))
            self.assertEqual(trace["credit"], "1"*pins.MAX_CYCLES)

    def test_all_nonempty_splits_are_feasible(self):
        for split in range(1, 64):
            with self.subTest(split=split):
                case = review.refresh_overlap(split)
                result = t05.check(case, [commands(trace) for trace in case["runs"]])
                self.assertEqual(result["status"], "PASS", result)
                for row in (result, result["latency_pass"]):
                    self.assertEqual(row["work"], 2048)
                    self.assertEqual(row["productive_banks"], 2)
        for split in (0, 64):
            with self.assertRaises(ValueError):
                review.refresh_overlap(split)

    def test_unused_open_bank_fails_in_either_pass(self):
        case = review.refresh_overlap()
        for i, trace in enumerate(case["runs"]):
            logs = [commands(t) for t in case["runs"]]
            logs[i] = commands(trace, delay_second_bank=True)
            base = pins.check(trace, logs[i])
            self.assertEqual(base["status"], "PASS", base)
            self.assertEqual(base["peak_open"], 2)
            result = t05.check(case, logs)
            self.assertEqual(result["status"], "MECHANISM_FAIL")
            self.assertIn(f"pass {i+1}", result["detail"])
            self.assertIn("no overlapping productive banks", result["detail"])
