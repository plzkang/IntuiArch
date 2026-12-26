"""Constructed numerical controls. None of these values are hardware results."""
import math
import unittest

from intuiarch.scoring import GATES, snapshot


def goal(n=1, runs=("r1",)):
    return dict(area=1, area_max=2, runs=list(runs), families={
        str(i): dict(throughput=1, throughput_min=0.1, power=1, power_max=2, weight=1/n)
        for i in range(n)})


def measurement(t=1, p=1, a=1, n=1):
    return dict(status="PASS", gates=dict.fromkeys(GATES, True), area=a,
                families={str(i): [dict(work=t, seconds=1, energy=p)] for i in range(n)})


def design(*conditions):
    return dict(status="PASS", runs={f"r{i}": r for i, r in enumerate(conditions, 1)})


OK = design(measurement())


class PhysicalRun(unittest.TestCase):
    def test_hbm_walkthrough(self):
        expected = [(32, 80), (16, 70), (24, 90), (20, 80)]
        measured = [(32, 80), (20, 77), (27, 81), (18, 84)]
        target = goal(4)
        run = measurement(a=.9, n=4)
        for key, (t, p), (rate, power) in zip(target["families"], expected, measured, strict=True):
            target["families"][key].update(throughput=t*1e9, power=p/1000)
            run["families"][key] = [dict(work=rate*200000, seconds=.0002, energy=power*2e-7)]
        result = snapshot(design(run), target)
        self.assertEqual(round(result["score"], 2), 52.39)
        stream = result["runs"]["r1"]["families"]["0"]
        self.assertAlmostEqual(stream["throughput"], 32e9)
        self.assertAlmostEqual(stream["power"], .08)
        self.assertAlmostEqual(stream["energy_per_work"], .08 / 32e9)
        self.assertEqual(result["runs"]["r1"]["xA"], 1/.9)

    def test_cumulative_work_time_and_energy(self):
        target = goal()
        whole = measurement(t=1.25, p=.875)
        split = measurement()
        samples = [dict(work=2, seconds=1, energy=2), dict(work=3, seconds=3, energy=1.5)]
        split["families"]["0"] = samples
        result = snapshot(design(split), target)
        self.assertEqual(result["score"], snapshot(design(whole), target)["score"])
        samples.reverse()
        self.assertEqual(result, snapshot(design(split), target))
        target["families"]["0"]["samples"] = 3
        self.assertIsNone(snapshot(design(split), target)["score"])

    def test_mean_cannot_hide_a_limit_violation(self):
        for bad in (dict(work=1, seconds=1, energy=2.1), dict(work=.05, seconds=1, energy=1)):
            run = measurement()
            run["families"]["0"].append(bad)
            self.assertEqual(snapshot(design(run), goal())["score"], 0)
        self.assertEqual(snapshot(design(measurement(a=2.01)), goal())["score"], 0)

    def test_median_of_complete_runs_including_zeroes(self):
        target = goal(runs=("r1", "r2", "r3"))
        bad, good, faster = dict(status="PHYSICAL_FAIL"), measurement(), measurement(t=1.4)
        result = snapshot(design(good, faster, bad), target)
        self.assertEqual(result["score"], 50)
        self.assertEqual(result["runs"]["r3"]["score"], 0)
        self.assertEqual(snapshot(design(faster, bad, bad), target)["score"], 0)
        self.assertIsNone(snapshot(design(good, faster, dict(status="INFRA_ERROR")), target)["score"])
        self.assertIsNone(snapshot(design(good), target)["score"])

    def test_physical_gates_and_incomplete_evidence(self):
        for key in GATES:
            run = measurement()
            run["gates"][key] = False
            result = snapshot(design(run), goal())
            with self.subTest(gate=key):
                expected = None if key in ("macro_power", "post_route") else 0
                self.assertEqual(result["score"], expected)
                self.assertIn(key, result["runs"]["r1"]["detail"])
            del run["gates"][key]
            self.assertIsNone(snapshot(design(run), goal())["score"])
        for bad in [0, -1, math.nan, math.inf, True, None, "1"]:
            with self.subTest(energy=bad):
                row = snapshot(design(measurement(p=bad)), goal())
                self.assertEqual(row["status"], "INFRA_ERROR")
                self.assertIsNone(row["score"])
        for bad in [{}, dict(status="PASS"), dict(status="PASS", runs={}), dict(status="UNKNOWN")]:
            self.assertIsNone(snapshot(bad, goal())["score"])
        self.assertIsNone(snapshot(design(measurement(n=2)), goal())["score"])
        target = goal()
        target["families"]["0"]["weight"] = .75
        self.assertIsNone(snapshot(OK, target)["score"])
