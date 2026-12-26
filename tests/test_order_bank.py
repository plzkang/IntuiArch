"""A public, paired T12 locality probe and its replay boundary."""
from collections import deque
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts/ihp"))
import review_order_bank as review
sys.path.pop(0)

from intuiarch.contracts import t12


def witness(case, spacing):
    """Accept duplicate offers on schedule and hold the book through stalls."""
    expected = t12.reference(case)
    arrivals = dict(case["lanes"][0])
    queue, events = deque(), []
    max_tick = max(arrivals)
    next_offer = 0
    for cycle in range(t12.LIMIT):
        pub = queue[0] if queue and cycle >= next_offer else None
        if pub is not None and cycle % 13 != 8:
            queue.popleft()
            next_offer = cycle + (spacing if pub[1] >= t12.ORDERS else 1)
        item = arrivals.get(cycle)
        if item:
            queue.append(expected[item[:2]])
        events.append((3 if item else 0, 0, pub))
        if cycle >= max_tick and not queue:
            return events + [(0, 1, None)] + [(0, 0, None)] * t12.GUARD
    raise AssertionError("did not drain")


class OrderBank(unittest.TestCase):
    def test_identical_visible_books_and_strided_updates(self):
        case, control = review.order_bank(), review.order_bank(spread=True)
        self.assertEqual(case, review.order_bank())
        expected = t12.reference(case)
        self.assertEqual(expected, t12.reference(control))
        self.assertEqual(len(expected), 1024)
        for source in (case, control):
            first, second = source["lanes"]
            self.assertEqual(first, second)
            self.assertEqual({m[3] for _, m in first[:256]}, set(range(256)))
            self.assertEqual([tick for tick, _ in first],
                             [64*(i//4) + i%4 for i in range(1024)])
        updates = case["lanes"][0][256:]
        self.assertEqual([m[3] for _, m in updates], list(range(0, 256, 32)) * 96)
        self.assertEqual([m[3] % 32 for _, m in control["lanes"][0][256:]],
                         list(range(8)) * 96)
        for i, (_, m) in enumerate(updates):
            turn = i // 8 % 24
            op = {22: t12.DELETE, 23: t12.ADD}.get(
                turn, t12.CANCEL if turn % 2 else t12.TRADE)
            self.assertEqual(m[2], op)
            _, _, symbol, bids, _ = expected[0, i+256]
            self.assertEqual(symbol, i % 8)
            best = (6, 31) if turn == 22 else (7, 30-turn if turn < 22 else 31)
            self.assertEqual((bids >> 13 & 7, bids & 8191), best)

    def test_offered_load_is_feasible_but_slow_publication_misses_qos(self):
        case = review.order_bank()
        good = t12.check(case, witness(case, 14))
        self.assertEqual(good["status"], "PASS")
        self.assertEqual((good["work"], good["dual_captures"]), (1024, 1024))
        slow = t12.check(case, witness(case, 20))
        self.assertEqual(slow["status"], "QOS_FAIL")
        self.assertIn("latency", slow["detail"])

    def test_offline_replays_a_failure_and_rejects_a_different_probe(self):
        with TemporaryDirectory() as tmp, patch.object(review.judge, "views", return_value=({}, b"")), \
                patch.object(review, "installed_tools", return_value={}), \
                patch.object(review.judge, "execute", return_value=(1, False)) as execute:
            root = Path(tmp)
            rtl = root/"fake.sv"
            rtl.write_bytes(b"fixture")
            args = rtl, root, root/"batch"
            report = review.run(*args)
            self.assertEqual(report["result"]["status"], "COMPILE_FAIL")
            self.assertEqual(review.run(*args, offline=True), report)
            with self.assertRaisesRegex(ValueError, "plan.json"):
                review.run(*args, offline=True, spread=True)
            execute.assert_called_once()
