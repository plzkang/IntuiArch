"""Exercise the frozen IHP retry policy without launching synthesis, P&R or GLS."""
from copy import deepcopy
from math import inf, nextafter
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

from intuiarch.protocol import ProtocolError
from intuiarch.scoring import FAILURES

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts/ihp"), *sys.path]):
    from intuiarch.model import common as flow


def point(*failed, hold=None):
    return dict(status="PASS", gates={k: k not in failed for k in flow.GATES},
                setup_ns=-0.01 if "setup" in failed else 0.1,
                hold_ns=hold if hold is not None else (-0.05 if "hold" in failed else 0),
                drc_violations=int("drc" in failed))


class RetryPolicy(unittest.TestCase):
    def test_all_gate_combinations(self):
        for mask in range(1 << len(flow.GATES)):
            failed = sorted(k for i, k in enumerate(flow.GATES) if mask & (1 << i))
            expected = "PHYSICAL_FAIL" if failed else "PASS"
            self.assertEqual(flow.classify(point(*failed)), (expected, failed, failed == ["hold"]))

    def test_boundary_and_first_closed_layout(self):
        for slack, retry in [(0, False), (-0.0, False), (-0.001, True), (-0.25, True),
                             (nextafter(-0.25, -inf), False), (-0.251, False)]:
            with self.subTest(hold_ns=slack):
                first = point(*(["hold"] if slack < 0 else []), hold=slack)
                attempt = Mock(side_effect=[first, point()])
                steps = flow.select(attempt)
                self.assertEqual(attempt.call_args_list, [call("base")] + [call("hold")] * retry)
                self.assertEqual(steps[0]["retry"], retry)
                self.assertEqual(steps[0]["evidence"], flow.sha(first))
                self.assertFalse(steps[-1]["retry"])

    def test_nonpass_status_overrides_apparent_hold_deficit(self):
        for status in FAILURES | {"INFRA_ERROR"}:
            with self.subTest(status=status):
                attempt = Mock(return_value=dict(point("hold"), status=status))
                history = flow.select(attempt)
                attempt.assert_called_once_with("base")
                self.assertEqual(history[0]["status"], status)
                self.assertFalse(history[0]["retry"])

    def test_incomplete_or_contradictory_evidence_stops_before_retry(self):
        def reject(record):
            attempt = Mock(return_value=record)
            with self.assertRaises((ProtocolError, KeyError)):
                flow.select(attempt)
            attempt.assert_called_once_with("base")

        for key in point("hold"):
            with self.subTest(missing=key):
                data = point("hold")
                del data[key]
                reject(data)
        for key in flow.GATES:
            with self.subTest(missing_gate=key):
                data = point("hold")
                del data["gates"][key]
                reject(data)
        for changes in (dict(hold=0), dict(setup=None), dict(other=True)):
            data = point("hold")
            data["gates"].update(changes)
            reject(data)
        for changes in (dict(hold_ns=0), dict(setup_ns=-0.01), dict(drc_violations=1),
                        dict(hold_ns=-inf), dict(setup_ns=float("nan")), dict(setup_ns=True)):
            reject(dict(point("hold"), **changes))


class FixedFlow(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.tech = self.root / "tech"
        self.tech.mkdir()
        (self.tech / "dummy.lib").write_bytes(b"test")
        # These unit fixtures replace the build entirely. Real archive checks
        # are exercised separately by test_report_integrity.
        self.enterContext(patch.object(flow.report_integrity, "verify_reports"))
        self.lock = flow.read(flow.LOCK_PATH)
        self.lock["technology"] = flow.sha(flow.technology(self.tech))
        self.enterContext(patch.object(flow, "freeze", return_value=deepcopy(self.lock)))
        self.build = self.enterContext(patch.object(flow.hw, "build", autospec=True))
        self.measure = self.enterContext(patch.object(flow.gls, "measure", side_effect=self.fake_measure))
        self.rtl = self.root / "design.sv"
        self.rtl.write_text("module test; endmodule\n")
        self.report = self.root / "report.json"
        self.record = dict(task="T01", source=flow.file_sha(self.rtl), status="PASS",
                           cases={k: dict(status="PASS") for k in flow.plugin("T01").FAMILIES})
        self.report.write_bytes(flow.encode(self.record))
        self.out = self.root / "result"

    def fake_measure(self, task, tech, build, report, dest, *, offline):
        tools = {k: self.lock["binaries"][k] for k in flow.gls.TOOLS}
        if not offline:
            dest.mkdir()
            (dest / "measurement.json").write_bytes(flow.encode(dict(engine=dict(tools=tools))))
        return point()

    def evaluate(self, route=1, *, offline=False):
        return flow.run(self.lock, self.tech, self.rtl, "T01", self.report, route, self.out, offline)

    def test_committed_hashes_and_unchanged_signoff(self):
        self.assertEqual(self.lock["recovery"], dict(max_retries_per_seed=1, max_deficit_ps=250,
                         triggers=["hold"], requires_complete_route=True, same_rtl=True, same_seed=True))
        self.assertEqual(self.lock["sources"], flow.sources())
        for name, expected in self.lock["platform"]["scripts"].items():
            self.assertEqual(flow.file_sha(flow.hw.HERE / name), expected, name)
        original = flow.hw.SCRIPTS
        for step in ("base", "hold"):
            expected = deepcopy(self.lock["platform"])
            expected["scripts"]["flow/route.tcl"] = flow.digest(flow.script(step))
            self.assertEqual(flow.platform(self.lock, step), expected)
            with flow.recipe(step, self.lock, False):
                self.assertEqual((flow.hw.SCRIPTS / "route.tcl").read_bytes(), flow.script(step))
                for name in ("ihp/constraints.sdc", "ihp/timing.tcl"):
                    self.assertEqual((flow.hw.SCRIPTS.parent / name).read_bytes(),
                                     (flow.hw.HERE / name).read_bytes())
            self.assertEqual(flow.hw.SCRIPTS, original)

        def commands(step):
            return [line for line in flow.script(step).decode().splitlines()
                    if not line.startswith("report_worst_slack ")]

        base = commands("base")
        self.assertIn("source $scripts/constraints.sdc", base)
        self.assertTrue(any("-or_seed $::env(ROUTE_SEED)" in line for line in base))
        self.assertEqual(commands("hold"), [line.replace("hold_margin 0.27", "hold_margin 0.51")
                         .replace("hold_margin 0.22", "hold_margin 0.47") for line in base])

    def test_hash_drift_rejected(self):
        for step in ("base", "hold"):
            bad = deepcopy(self.lock)
            bad["sources"]["steps"][step] = "0" * 64
            with self.assertRaises(ProtocolError):
                flow.validate(bad, self.tech, offline=True)
            bad = deepcopy(self.lock)
            bad["platform"]["scripts"]["ihp/constraints.sdc"] = "0" * 64
            with self.assertRaisesRegex(ProtocolError, "physical recipe drift"):
                with flow.recipe(step, bad, False):
                    self.fail("accepted changed SDC")

    def test_each_seed_has_one_retry_with_same_rtl_and_seed(self):
        for route in (1, 2, 3):
            with self.subTest(route=route):
                self.out = self.root / str(route)
                self.build.reset_mock()
                self.build.side_effect = [point("hold"), point("hold")]
                result = self.evaluate(route)
                self.assertEqual(result["status"], "PHYSICAL_FAIL")
                self.assertEqual(result["retries"], 1)
                self.assertFalse(result["recovered"])
                self.assertEqual([a["retry"] for a in result["attempts"]], [True, False])
                self.assertEqual(self.build.call_count, 2)
                for step, invocation in zip(("base", "hold"), self.build.call_args_list):
                    request = flow.read(self.out / step / "implementation.json")
                    self.assertEqual(request["source"], self.record["source"])
                    self.assertEqual(request["route"], route)
                    self.assertEqual(request["hardware"], flow.platform(self.lock, step))
                    self.assertEqual(invocation.args, (self.out / step / "build", self.tech, "T01",
                                     self.rtl.read_text(), route, flow.sha(request), False))
        self.measure.assert_not_called()

    def test_recovery_and_verified_replay(self):
        self.build.side_effect = [point("hold"), point()] * 2
        result = self.evaluate()
        self.assertEqual(result["initial_status"], "PHYSICAL_FAIL")
        self.assertEqual(result["status"], "PASS")
        self.assertTrue(result["recovered"])
        self.assertEqual(result["selected"], "hold")
        self.assertEqual(self.measure.call_args.args[2], self.out / "hold/build")
        self.assertEqual(self.evaluate(offline=True), result)
        path = self.out / "hold/implementation.json"
        path.write_bytes(flow.encode(dict(flow.read(path), route=2)))
        self.build.side_effect = [point("hold")]
        with self.assertRaisesRegex(ProtocolError, "implementation.json"):
            self.evaluate(offline=True)

    def test_success_never_rerolls_or_accepts_an_extra_attempt(self):
        self.build.return_value = point()
        result = self.evaluate()
        self.assertEqual(result["selected"], "base")
        self.assertEqual(result["retries"], 0)
        self.build.assert_called_once()
        (self.out / "hold").mkdir()
        with self.assertRaisesRegex(ProtocolError, "unplanned attempt"):
            self.evaluate(offline=True)

    def test_measurement_failure_never_restarts_implementation(self):
        self.build.return_value = point()
        self.measure.side_effect = RuntimeError("synthetic tool failure")
        with self.assertRaisesRegex(RuntimeError, "synthetic tool failure"):
            self.evaluate()
        self.build.assert_called_once()
        self.assertFalse((self.out / "hold").exists())

    def test_reject_invalid_route_and_unaccepted_rtl(self):
        for route in (True, 0, 4):
            with self.assertRaises(ProtocolError):
                self.evaluate(route)
        cases = deepcopy(self.record["cases"])
        cases[next(iter(cases))]["status"] = "BEHAVIOR_FAIL"
        for change in (dict(task="T02"), dict(source="0" * 64), dict(status="INFRA_ERROR"),
                       dict(cases={}), dict(cases=cases)):
            self.report.write_bytes(flow.encode(dict(self.record, **change)))
            with self.assertRaises(ProtocolError):
                self.evaluate()
        self.build.assert_not_called()

    def test_replay_cannot_switch_seed_or_even_a_matching_rtl_report_pair(self):
        self.build.return_value = point("setup")
        self.evaluate()
        with self.assertRaisesRegex(ProtocolError, "request.json"):
            self.evaluate(2, offline=True)
        self.rtl.write_text("module another; endmodule\n")
        self.report.write_bytes(flow.encode(dict(self.record, source=flow.file_sha(self.rtl))))
        with self.assertRaisesRegex(ProtocolError, "request.json"):
            self.evaluate(offline=True)
        self.build.assert_called_once()


if __name__ == "__main__":
    unittest.main()
