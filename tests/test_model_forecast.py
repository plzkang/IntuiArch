"""Synthetic records only. Forecasts must never change the submitted design."""
from copy import deepcopy
import json
import unittest

from intuiarch import codex
from intuiarch.model import forecast
from intuiarch.scoring import GATES


NAMES = ("redirect", "chase", "overlap", "trap")
ESTIMATE = dict(area_um2=60, fmax_mhz=137.5, families={
    name: dict(throughput=700000, power_w=.5, latency_ns=3000) for name in NAMES})
LINE = "// INTUIARCH_PREDICT " + json.dumps(ESTIMATE)


def route(area, scale=1):
    # Different durations distinguish weighted totals from mean rates and powers.
    return dict(status="PASS", area=area, gates=dict.fromkeys(GATES, True),
                setup_ns=2.5, hold_ns=.1, families={
                    name: [dict(status="PASS", work=3, seconds=1e-6*scale, energy=.1e-6*scale),
                           dict(status="PASS", work=4, seconds=3e-6*scale, energy=1.5e-6*scale)]
                    for name in NAMES})


class Predictions(unittest.TestCase):
    def test_estimate_field_contains_only_the_sealed_estimates(self):
        sealed = dict(checkpoint="C2", submission="private-rtl", receipt="private-receipt",
                      plan="private-plan", prediction=dict(status="VALID", **ESTIMATE))
        text = forecast.estimate_field(sealed)
        self.assertIn("C2", text)
        self.assertNotIn("private-", text)
        self.assertEqual(json.loads(text.splitlines()[-1]), {"估计PPA": ESTIMATE})
        for reason in ("MISSING", "INVALID"):
            sealed["prediction"] = dict(status=reason, detail="private-detail")
            text = forecast.estimate_field(sealed)
            self.assertNotIn("private-", text)
            self.assertEqual(json.loads(text.splitlines()[-1]), {"估计PPA": None})

    def test_format(self):
        text = forecast.instructions(NAMES)
        for token in (*NAMES, "area_um2", "fmax_mhz", "throughput", "power_w", "latency_ns",
                      "50 MHz", "KEEP", "REVERT", "SEARCH", "// INTUIARCH_PREDICT {json}"):
            self.assertIn(token, text)
        clean, prediction = forecast.split("  "+LINE+"\r\nKEEP", NAMES)
        self.assertEqual(clean, "KEEP")
        self.assertEqual(prediction, dict(status="VALID", **ESTIMATE))

    def test_nomination_invariance(self):
        source = "module x;\nwire before_;\nendmodule\n"
        history = [dict(submission="a"*64)]
        patch = "<<<<<<< SEARCH\nwire before_;\n=======\nwire after_;\n>>>>>>> REPLACE"
        for action in (source, "KEEP", "REVERT C0", patch):
            expected = codex.nominate(action, source, history)
            for prefix, status in [
                    ("", "MISSING"), (LINE+"\n", "VALID"),
                    (LINE+"\n"+LINE+"\n", "INVALID"),
                    ("// INTUIARCH_PREDICT {oops\n", "INVALID"),
                    ("// INTUIARCH_PREDICT {\n  \"families\": {}\n}\n", "INVALID"),
                    ("INTUIARCH_PREDICT {}\n", "INVALID")]:
                clean, parsed = forecast.split(prefix+action, NAMES)
                self.assertEqual(parsed["status"], status)
                self.assertEqual(clean, action)
                self.assertEqual(codex.nominate(clean, source, history), expected)
            for answer in (action+"\n"+LINE, "```sv\n"+LINE+"\n"+action+"\n```"):
                clean, _ = forecast.split(answer, NAMES)
                self.assertEqual(codex.nominate(clean, source, history), expected)

    def test_embedded_comments_preserved(self):
        answer = "<<<<<<< SEARCH\n"+LINE+"\n=======\n// new comment\n>>>>>>> REPLACE"
        self.assertEqual(forecast.split(answer, NAMES)[0], answer)
        self.assertEqual(forecast.split(LINE+"\n"+answer, NAMES)[0], answer)

    def test_reject_invalid_data(self):
        for line in (LINE.replace("137.5", "false"), LINE.replace("137.5", "-1"),
                     LINE.replace("137.5", "1e999"), LINE.replace("137.5", "9"*4000),
                     LINE.replace("137.5", '"137.5"'), LINE.replace("0.5", "0"),
                     LINE.replace("0.5", "NaN"), LINE.replace("137.5", '137.5, "fmax_mhz": 4'),
                     LINE.replace("trap", "extra"), LINE.replace("power_w", "power"),
                     LINE.replace("137.5", '137.5, "score": 1'), "// INTUIARCH_PREDICT []"):
            clean, prediction = forecast.split(line+"\nKEEP", NAMES)
            self.assertEqual(clean, "KEEP")
            self.assertEqual(prediction["status"], "INVALID")

    def test_paired_runs_and_units(self):
        _, pred = forecast.split(LINE+"\nKEEP", NAMES)
        snapshot = dict(status="PASS", runs={"1": route(30, 9), "2": route(50), "3": route(70, 2)})
        before = deepcopy((pred, snapshot))
        report = forecast.compare(pred, snapshot)
        self.assertEqual(before, (pred, snapshot))
        self.assertEqual(report["valid_runs"], ["1", "2", "3"])
        self.assertEqual(report["area_um2"]["measured"], 50)
        self.assertEqual(report["area_um2"]["relative_error"], .2)
        self.assertEqual(report["fmax_mhz"]["predicted"], 137.5)
        self.assertIsNone(report["fmax_mhz"]["measured"])
        self.assertIsNone(report["fmax_mhz"]["relative_error"])
        self.assertIn("Fmax", report["fmax_mhz"]["reason"])
        for row in report["families"].values():
            self.assertAlmostEqual(row["throughput"]["measured"], 875000)
            self.assertAlmostEqual(row["throughput"]["relative_error"], -.2)
            self.assertAlmostEqual(row["throughput"]["absolute_relative_error"], .2)
            self.assertAlmostEqual(row["power_w"]["measured"], .4)
            self.assertAlmostEqual(row["latency_ns"]["error"], -1000)

    def test_exclusions_and_missing_data(self):
        _, pred = forecast.split(LINE, NAMES)
        timing, incomplete = route(20), route(30)
        timing["gates"]["setup"] = False
        incomplete["families"]["trap"][0]["energy"] = 0
        runs = {"1": route(70), "2": timing, "3": incomplete}
        report = forecast.compare(pred, dict(status="PASS", runs=runs))
        self.assertEqual(report["valid_runs"], ["1"])
        self.assertIn("setup", report["excluded_runs"]["2"])
        self.assertIn("trap", report["excluded_runs"]["3"])
        self.assertEqual(report["area_um2"]["measured"], 70)
        runs["1"] = dict(status="PHYSICAL_FAIL")
        for snapshot in (None, dict(status="PASS", runs=runs),
                         dict(status="COMPILE_FAIL", runs={"1": route(70)})):
            result = forecast.compare(pred, snapshot)
            self.assertFalse(result["valid_runs"])
            self.assertIsNone(result["area_um2"]["measured"])
            self.assertTrue(result["families"]["trap"]["throughput"]["reason"])
            json.dumps(result, allow_nan=False)
        for missing in (None, {"status": "MISSING"}, {"status": "INVALID"}, {"status": "VALID"}):
            self.assertTrue(forecast.compare(missing, None)["reason"])
