"""Exercise the complete physical time allowance without sleeping or starting EDA."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import intuiarch.model.common as flow
from intuiarch.model import deadline
from intuiarch.protocol import ProtocolError


NS = 1_000_000_000
BUDGET = 3600*NS


def point(hold=False):
    return dict(status="PASS", gates={g: g != "hold" or not hold for g in flow.GATES},
                setup_ns=0.1, hold_ns=-0.05 if hold else 0.02, drc_violations=0)


class CommonDeadline(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.tech = self.root/"tech"
        self.tech.mkdir()
        (self.tech/"dummy.lib").write_bytes(b"test")
        # These unit fixtures replace the build entirely. Real archive checks
        # are exercised separately by test_report_integrity.
        self.enterContext(patch.object(flow.report_integrity, "verify_reports"))
        self.lock = flow.read(flow.LOCK_PATH)
        self.lock["technology"] = flow.sha(flow.technology(self.tech))
        self.enterContext(patch.object(flow, "freeze", return_value=deepcopy(self.lock)))

        self.rtl = self.root/"design.sv"
        self.rtl.write_text("module test; endmodule\n")
        self.report = self.root/"report.json"
        record = dict(task="T01", source=flow.file_sha(self.rtl), status="PASS",
                      cases={k: dict(status="PASS") for k in flow.plugin("T01").FAMILIES})
        self.report.write_bytes(flow.encode(record))
        self.out = self.root/"result"
        self.dest = self.out/"measurements"/flow.sha(record)
        self.start = self.dest/"backend-start.json"
        self.finish = self.dest/"backend-clock.json"

        # Use the real persistent clock with independently controlled tool costs.
        self.now = 10_000*NS
        clock = self.enterContext(patch.object(deadline, "time"))
        clock.time_ns.side_effect = clock.monotonic_ns.side_effect = lambda: self.now
        self.cost = {}
        self.failures = {}
        self.hold = False
        self.launched = []
        self.build = self.enterContext(patch.object(flow.hw, "build", autospec=True,
                                                    side_effect=self.fake_build))
        self.measure = self.enterContext(patch.object(flow.gls, "measure",
                                                      side_effect=self.fake_measure))

    def spend(self, step):
        self.launched.append((step, deadline.remaining(7200)))
        self.now += self.cost.get(step, 0)
        if step in self.failures:
            raise self.failures[step]

    def fake_build(self, folder, tech, task, source, route, lock, offline=False):
        stage = folder.parent.name
        if not offline:
            self.spend(stage)
        return point(self.hold and stage == "base")

    def fake_measure(self, task, tech, build, report, dest, *, offline):
        if not offline:
            self.spend("power")
            dest.mkdir()
            tools = {k: self.lock["binaries"][k] for k in flow.gls.TOOLS}
            (dest/"measurement.json").write_bytes(flow.encode(dict(engine=dict(tools=tools))))
        return point()

    def evaluate(self, offline=False):
        return flow.run(self.lock, self.tech, self.rtl, "T01", self.report, 1, self.out, offline)

    def assert_timeout(self, result):
        self.assertEqual(result["status"], "BUDGET_EXCEEDED")
        self.assertNotIn("selected", result)
        self.assertNotIn("physical", result)
        self.assertFalse(result["recovered"])
        self.assertEqual(result, flow.read(self.dest/"result.json"))
        timer = flow.read(self.finish)
        self.assertTrue(timer["timed_out"])
        self.assertEqual(result["backend_seconds"], 3600)
        self.assertEqual(result["clock_sha256"], flow.sha(timer))
        self.assertEqual(result["elapsed_ns"], timer["elapsed_ns"])
        # A timeout may interrupt an implementation before a complete build
        # exists. Replaying the verdict must never try to resume that build.
        self.build.reset_mock()
        self.measure.reset_mock()
        self.now += 2*BUDGET
        for offline in (True, False):
            self.assertEqual(self.evaluate(offline), result)
        self.build.assert_not_called()
        self.measure.assert_not_called()

    def test_early_worker_timeout_stops_every_stage(self):
        self.cost["base"] = 5*NS
        self.failures["base"] = deadline.BackendTimeout("worker exhausted the remaining time")
        result = self.evaluate()
        self.assertEqual(self.launched, [("base", 3600)])
        self.assertFalse((self.out/"hold").exists())
        self.measure.assert_not_called()
        self.assertTrue(flow.read(self.finish)["timeout_raised"])
        self.assert_timeout(result)

    def test_short_gate_tool_timeout_ends_route_and_replays(self):
        def interrupted_measure(task, tech, build, report, dest, *, offline):
            with TemporaryDirectory() as tmp:
                flow.hw.run(Path(tmp), ["iverilog"], 300, {}, "compile.log")
                self.fail("timed-out compile proceeded to gate verification")

        self.measure.side_effect = interrupted_measure
        with patch.object(flow.hw, "execute", return_value=(-9, True)) as run:
            result = self.evaluate()
        run.assert_called_once()
        timer = flow.read(self.finish)
        self.assertTrue(timer["timeout_raised"])
        self.assertLess(timer["elapsed_ns"], BUDGET)
        self.assert_timeout(result)

    def test_expired_interruption_cannot_restart_the_budget(self):
        self.cost["base"] = 60*NS
        self.failures["base"] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.evaluate()
        start = self.start.read_bytes()
        self.assertFalse(self.finish.exists())
        self.failures.clear()
        with self.assertRaises(ProtocolError):
            self.evaluate(offline=True)
        self.now += BUDGET-60*NS
        result = self.evaluate()
        self.assertEqual(self.start.read_bytes(), start)
        self.assertEqual(self.build.call_count, 1)
        self.measure.assert_not_called()
        self.assert_timeout(result)

    def test_pure_hold_failure_at_deadline_cannot_schedule_repair(self):
        self.hold = True
        self.cost["base"] = BUDGET
        result = self.evaluate()
        self.build.assert_called_once()
        self.measure.assert_not_called()
        self.assertFalse((self.out/"hold").exists())
        self.assertEqual(result["retries"], 0)
        self.assertEqual([a["step"] for a in result["attempts"]], ["base"])
        self.assertFalse(result["attempts"][0]["retry"])
        self.assert_timeout(result)

    def test_repair_has_only_the_fraction_left_from_base(self):
        self.hold = True
        self.cost = {"base": BUDGET-NS//8, "hold": NS//8}
        self.failures["hold"] = deadline.BackendTimeout("repair timed out")
        result = self.evaluate()
        self.assertEqual(self.launched, [("base", 3600), ("hold", 0.125)])
        self.assertEqual(result["retries"], 1)
        self.assertEqual([a["step"] for a in result["attempts"]], ["base", "hold"])
        self.measure.assert_not_called()
        self.assert_timeout(result)

    def test_apparently_successful_measurement_overruns_by_one_nanosecond(self):
        self.cost = {"base": 3500*NS, "power": 100*NS+1}
        result = self.evaluate()
        self.assertEqual(self.launched, [("base", 3600), ("power", 100)])
        self.assertEqual(flow.read(self.finish)["elapsed_ns"], BUDGET+1)
        self.assert_timeout(result)

    def test_success_one_nanosecond_inside_budget_replays_without_launch(self):
        self.hold = True
        self.cost = {"base": 3200*NS, "hold": 300*NS, "power": 100*NS-1}
        result = self.evaluate()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["selected"], "hold")
        self.assertEqual(self.launched, [("base", 3600), ("hold", 400), ("power", 100)])
        self.assertEqual(flow.read(self.finish)["elapsed_ns"], BUDGET-1)
        clock = self.finish.read_bytes()
        self.launched.clear()
        self.now += 2*BUDGET
        for offline in (True, False):
            self.assertEqual(self.evaluate(offline), result)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.finish.read_bytes(), clock)

    def test_blind_review_spends_only_remaining_time_on_closed_layout(self):
        self.cost = {"base": 3500*NS, "power": 50*NS}
        first = self.evaluate()
        self.assertEqual(first["status"], "PASS")
        acceptance = self.report.read_bytes()
        self.report.write_bytes(flow.encode(dict(flow.read(self.report), seed=42)))
        self.now += BUDGET  # Queued, no active workload.
        second = self.evaluate()
        self.assertEqual(second["status"], "BUDGET_EXCEEDED")
        self.assertEqual(second["elapsed_ns"], BUDGET)
        self.assertEqual(self.launched, [("base", 3600), ("power", 100), ("power", 50)])
        self.assertEqual(self.evaluate(True), second)
        self.report.write_bytes(acceptance)
        self.assertEqual(self.evaluate(True), first)

    def test_different_workload_cannot_restart_expired_build(self):
        self.failures["base"] = deadline.BackendTimeout("aborted before a build was sealed")
        first = self.evaluate()
        self.assertEqual(first["status"], "BUDGET_EXCEEDED")
        acceptance = self.report.read_bytes()
        self.failures.clear()
        self.report.write_bytes(flow.encode(dict(flow.read(self.report), seed=44)))
        second = self.evaluate()
        self.assertEqual(second["status"], "BUDGET_EXCEEDED")
        self.build.assert_called_once()
        self.measure.assert_not_called()
        self.assertEqual(self.evaluate(True), second)
        self.report.write_bytes(acceptance)
        self.assertEqual(self.evaluate(True), first)

    def test_new_work_is_blocked_while_interrupted(self):
        self.failures["base"] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.evaluate()
        self.report.write_bytes(flow.encode(dict(flow.read(self.report), seed=44)))
        with self.assertRaises(ProtocolError):
            self.evaluate()
        self.build.assert_called_once()
        self.measure.assert_not_called()

    def test_gate_mismatch_is_terminal_without_repair(self):
        def mismatch(*args, **kwargs):
            self.fake_measure(*args, **kwargs)
            return dict(status="INSUFFICIENT_EVIDENCE", detail="gate/RTL mismatch",
                        manifest_sha256="d"*64)

        self.measure.side_effect = mismatch
        result = self.evaluate()
        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(result["retries"], 0)
        self.assertNotIn("physical", result)
        self.assertEqual(self.evaluate(True), result)
        self.assertEqual(self.launched, [("base", 3600), ("power", 3600)])

    def test_replay_rejects_changed_clock_even_if_fields_agree(self):
        self.cost["base"] = 30*NS
        result = self.evaluate()
        self.launched.clear()
        for path, changes in (
            (self.start, {"limit_seconds": 3601}),
            (self.finish, {"timed_out": True}),
            (self.finish, {"elapsed_ns": 30*NS+1}),
            # This pair remains internally consistent and below the limit.
            # The recorded result must bind the original completion evidence.
            (self.finish, {"elapsed_ns": 30*NS+1, "finished_ns": self.now+1}),
        ):
            with self.subTest(path=path.name, changes=changes):
                original = path.read_bytes()
                path.write_bytes(flow.encode(dict(flow.read(path), **changes)))
                try:
                    with self.assertRaises(ProtocolError):
                        self.evaluate(offline=True)
                finally:
                    path.write_bytes(original)
        self.assertEqual(self.evaluate(offline=True), result)
        self.assertEqual(self.launched, [])
