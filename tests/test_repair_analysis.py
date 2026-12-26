from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from intuiarch.model import ppa
from intuiarch.protocol import ProtocolError
from intuiarch.scoring import GATES

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"scripts/ihp"), *sys.path]):
    import repair_analysis as sim

NAMES = ("a", "b", "c", "d")
POLICY = ppa.policy(NAMES)


def route(n, trigger=False, status="PASS"):
    steps = []
    if trigger:
        steps.append(dict(step="base", status="PHYSICAL_FAIL", retry=True, failed=["hold"]))
    step = "hold" if trigger else "base"
    steps.append(dict(step=step, status=status, retry=False, failed=[]))
    row = dict(flow=sim.PIN, task="T01", source="a"*64, report="f"*64, route=n, attempts=steps,
               initial_status=steps[0]["status"], retries=int(trigger), status=status,
               recovered=trigger and status == "PASS")
    if status == "PASS":
        sample = dict(work=n, seconds=1, energy=1, latency_ns=10**9)
        row.update(selected=step, physical=dict(status="PASS", area=1, gates=dict.fromkeys(GATES, True),
                   families={k:[sample] for k in NAMES}, manifest_sha256=str(n)*64))
    return row


class RepairAnalysis(unittest.TestCase):
    def test_charge_applies_even_outside_the_median(self):
        for count in range(4):
            rows = [route(n, n <= count) for n in range(1, 4)]
            original = deepcopy(rows)
            result = sim.analyze(reversed(rows), POLICY, retention=0.9)
            self.assertEqual(result["triggered"], list(range(1, count+1)))
            self.assertAlmostEqual(result["original"]["score"], 2)
            self.assertAlmostEqual(result["proposed_score"], 2 * 0.9**count)
            self.assertEqual(rows, original)

    def test_failed_repair_costs_one_trigger_and_the_failed_route_is_zero(self):
        rows = [route(1, True, "PHYSICAL_FAIL"), route(2), route(3)]
        result = sim.analyze(rows, POLICY, retention=0.95)
        self.assertEqual(result["original"]["runs"]["1"]["score"], 0)
        self.assertEqual(result["triggered"], [1])
        self.assertAlmostEqual(result["proposed_score"], 1.9)

    def test_post_route_timeout_or_gate_mismatch_is_zero(self):
        for failure in (dict(status="BUDGET_EXCEEDED", timed_out=True),
                        dict(status="INSUFFICIENT_EVIDENCE", mismatch="b"*64)):
            row = route(1, True)
            row.pop("physical")
            row.pop("selected")
            row.update(failure, recovered=False)
            result = sim.analyze([row, route(2), route(3)], POLICY, retention=0.9)
            self.assertEqual(result["original"]["runs"]["1"]["score"], 0)
            self.assertEqual(result["triggered"], [1])
            self.assertAlmostEqual(result["proposed_score"], 1.8)

    def test_zero_and_unavailable_survive(self):
        for failure in ("BEHAVIOR_FAIL", "MECHANISM_FAIL", "QOS_FAIL", "PHYSICAL_FAIL", "INFRA_ERROR"):
            rows = [route(1, status=failure), route(2, status=failure), route(3, True)]
            score = sim.analyze(rows, POLICY, retention=0.95)["proposed_score"]
            self.assertEqual(score, None if failure == "INFRA_ERROR" else 0)
        budget = ppa.policy(NAMES, power_max=0.99)
        self.assertEqual(sim.analyze([route(n, True) for n in range(1, 4)], budget,
                                     retention=0.95)["proposed_score"], 0)

    def test_reject_invalid_or_mixed_history(self):
        rows = [route(1, True), route(2), route(3)]
        for value in [0., 1., -0.1, float("nan"), True, None]:
            with self.assertRaises(ProtocolError):
                sim.analyze(rows, POLICY, retention=value)
        for key, value in (("source", "c"*64), ("report", "d"*64), ("flow", "f"*64),
                           ("task", "T02"), ("route", 3), ("retries", 2), ("recovered", False)):
            with self.assertRaises(ProtocolError):
                sim.analyze([dict(rows[0], **{key:value}), *rows[1:]], POLICY, retention=0.9)
        rows[0]["attempts"][0]["failed"].append("drc")
        with self.assertRaises(ProtocolError):
            sim.analyze(rows, POLICY, retention=0.9)
