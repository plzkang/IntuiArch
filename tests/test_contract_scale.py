"""Synthetic vectors for the default Model total. No model or RTL fixtures."""
from copy import deepcopy
import unittest

from intuiarch.model import control, ppa, report, scale
from intuiarch.protocol import ProtocolError
from intuiarch.scoring import GATES


def route(task, speed=1, *, power=0.001, area=1_000_000, work=1):
    families = {}
    for name, deadline in scale.contract(task)["cycles"].items():
        seconds = deadline / speed / ppa.MEASUREMENT_HZ
        families[name] = [dict(work=work, seconds=seconds, latency_ns=seconds * 1e9,
                               energy=seconds * power)]
    return dict(status="PASS", area=area, families=families, gates=dict.fromkeys(GATES, True))


def point(task, speed=1, **kwargs):
    return dict(status="PASS", runs={k: route(task, speed, **kwargs) for k in ppa.RUNS})


def matrix(trials=1):
    return [dict(task=t, trial=i, C0=point(t), C4=point(t))
            for t in control.TASKS for i in range(1, trials + 1)]


class ModelPoints(unittest.TestCase):
    def test_single_route_is_never_ranked_or_replaced(self):
        rules = control.policies(1, {}, None, single=True)
        rows = matrix()
        for row in rows:
            for cp in ("C0", "C4"):
                row[cp]["runs"] = {"1":row[cp]["runs"]["1"]}
        rows[0]["C4"]["runs"]["1"]["gates"]["setup"] = False
        group = {"a":rows, "b":deepcopy(rows)}
        doc = report.report(group, group, rules, commitment="f"*64)
        attest = [dict(reviewer=name, evidence_sha256=doc["evidence_sha256"],
                       result_sha256=doc["result_sha256"]) for name in ("A", "B")]
        doc = report.report(group, group, rules, attest, commitment="f"*64)
        self.assertEqual(doc["blockers"], ["SINGLE_TRIAL_SINGLE_ROUTE"])
        self.assertEqual(doc["status"], "DIAGNOSTIC")
        self.assertFalse(doc["ranked"])
        self.assertFalse(doc["comparisons"])
        self.assertEqual(doc["systems"]["a"]["score"], 46.875)
        self.assertEqual(doc["systems"]["a"]["tasks"]["T01"]["score"], 12.5)
        self.assertIsNone(doc["public"]["systems"]["a"]["score"])
        for invalid in ({"2":route("T01")}, point("T01")["runs"], {}):
            self.assertEqual(ppa.snapshot(dict(status="PASS", runs=invalid),
                                          rules["T01"])["status"], "INFRA_ERROR")
        with self.assertRaisesRegex(ProtocolError,"one trial"):
            ppa.summarize(control.TASKS,3,rows,targets=rules)
        rules["T02"] = control.scoring("T02")
        with self.assertRaisesRegex(ProtocolError,"routing plans"):
            ppa.summarize(control.TASKS,1,rows,targets=rules)

    def test_locked_windows_and_units(self):
        expected = [12000,8192,20992,24000,1200,80000,800,3000,None,80000,262144,22528]
        self.assertIn("model/scale.py", control.code_lock())
        for task, cycles in zip(control.TASKS, expected, strict=True):
            packet = control.packet(task)
            rule = packet["scoring"]
            self.assertIn("100*R/(1+R)", packet["spec"])
            self.assertIsNone(rule["reference"])
            self.assertEqual(rule["scale"]["cycles"], dict.fromkeys(packet["families"], cycles)
                             if cycles else dict(directional=6152192, stripes=3694592,
                                                 switch=3080192, backpressure=6152192))
            self.assertAlmostEqual(ppa.snapshot(point(task), rule)["score"], 50)

    def test_unit_invariance_alpha_and_efficiency(self):
        rule = control.scoring("T02", alpha=2)
        a = ppa.snapshot(point("T02", 2), rule)
        b = ppa.snapshot(point("T02", 2, work=8), rule)
        self.assertAlmostEqual(a["score"], 80)
        self.assertEqual(a["score"], b["score"])
        self.assertAlmostEqual(b["raw_score"] / a["raw_score"], 64)
        for change in (dict(power=.004), dict(area=4_000_000)):
            self.assertAlmostEqual(ppa.snapshot(point("T02", 2, **change), rule)["score"], 200/3)

    def test_geometric_mean_before_mapping_and_gates_before_median(self):
        cp = point("T01")
        # R = (16 * 1 * 1 * 1) ** .25 = 2 on one route.
        cp["runs"]["1"]["families"]["trap"] = route("T01", 16)["families"]["trap"]
        cp["runs"]["2"]["gates"]["hold"] = False
        cp["runs"]["3"] = route("T01", 4)
        result = ppa.snapshot(cp, control.scoring("T01"))
        self.assertAlmostEqual(result["score"], 200/3)
        self.assertEqual(result["runs"]["2"]["score"], 0)
        self.assertEqual(ppa.snapshot(cp, control.scoring("T01", limits={"area_max": 1}))["score"], 0)

    def test_bad_scales_are_rejected(self):
        rule = control.scoring("T02")
        for key, value in (("area_um2", 1), ("task", "T01"), ("task", []),
                           ("cycles", {}), ("protocol", "unknown")):
            invalid = deepcopy(rule)
            invalid["scale"][key] = value
            with self.assertRaises(ProtocolError):
                ppa.validate(invalid)
        for other in (control.scoring("T01"), control.scoring("T02", 2),
                      ppa.policy(rule["families"])):
            with self.assertRaises(ProtocolError):
                ppa.summarize(["T01","T02"], 1, [], targets={"T01":control.scoring("T01"), "T02":other})

    def test_equal_tasks_fixed_trials_and_bounded_missing_endpoint(self):
        rules = control.policies(1, {}, None)
        rows = matrix(3)
        for row in rows:
            if row["task"] == "T08":
                row["C4"] = dict(status="INFRA_ERROR")
        result = ppa.summarize(control.TASKS, 3, rows, targets=rules, full=True)
        self.assertIsNone(result["score"])
        self.assertEqual(result["status"], "INFRA_ERROR")
        self.assertEqual(result["tasks"]["T08"]["score_bounds"], [12.5, 87.5])
        self.assertEqual(result["score_bounds"], [46.875, 53.125])
        for row in rows:
            if row["task"] == "T08":
                row["C4"] = dict(status="PHYSICAL_FAIL")
        rows[0]["C0"] = dict(status="BEHAVIOR_FAIL")
        result = ppa.summarize(control.TASKS, 3, rows, targets=rules, full=True)
        self.assertEqual(result["tasks"]["T08"]["score"], 12.5)
        self.assertAlmostEqual(result["score"], 46.875 - 12.5/36)
        self.assertEqual(result["score_bounds"], [result["score"]]*2)
        self.assertAlmostEqual(sum(t["contribution"] for t in result["tasks"].values()), result["score"])

    def test_publication_requires_review_and_keeps_acceptance_score(self):
        rules = control.policies(1, {}, None)
        primary = {"x":matrix(3)}
        review = deepcopy(primary)
        review["x"][0]["C0"] = point("T01", 2)
        result = report.report(primary, review, rules, commitment="a"*64)
        self.assertEqual(result["blockers"], ["TWO_REPLAYS_REQUIRED"])
        self.assertIsNone(result["public"]["systems"]["x"]["score"])
        self.assertNotIn("score_bounds", result["public"]["systems"]["x"])
        self.assertGreater(result["review"]["x"]["score"], 50)
        attest = [dict(reviewer=name, evidence_sha256=result["evidence_sha256"],
                       result_sha256=result["result_sha256"]) for name in ("A", "B")]
        public = report.report(primary, review, rules, attest, commitment="a"*64)["public"]
        self.assertEqual(public["systems"]["x"]["score_scale"], scale.PROTOCOL)
        self.assertEqual(public["ranking"], [dict(rank=1, system="x", score=50)])
