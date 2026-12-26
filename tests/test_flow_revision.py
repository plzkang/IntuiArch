"""Both historical and current engines must remain independently replayable."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from intuiarch.evidence import read, sha

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"scripts/ihp"), *sys.path]):
    from verify_common import ENGINES, PIN
from intuiarch.model import common


class CommonRevision(unittest.TestCase):
    def test_locks_are_distinct_and_only_current_judge_is_selected(self):
        legacy = Path(__file__).resolve().parents[1]/"scripts/ihp"
        pins = {sha(read(legacy/d/"flow.lock.json")) for d in ("fixed","fixed2","fixed3")}
        self.assertEqual(len(pins), 3)
        self.assertNotIn(PIN, pins)
        self.assertEqual(ENGINES, {PIN: common})
        config = read(common.LOCK_PATH)
        self.assertEqual(config["sources"], common.sources())
        self.assertEqual(config["protocol"], common.PROTOCOL)
        self.assertEqual(config["backend_seconds"], 3600)

    def test_current_flow_freezes_the_grid_and_preserves_final_gates(self):
        v3 = common
        current = read(common.LOCK_PATH)
        self.assertIn("model/supply.py", current["sources"]["framework"])
        for stage in current["order"]:
            script = v3.script(stage).decode()
            self.assertIn("check_power_grid -net $supply", script)
            self.assertIn("add_pdn_connect -grid sram -layers {Metal4 Metal5}", script)
            self.assertIn("add_pdn_connect -grid sram -layers {Metal5 TopMetal1}", script)
            self.assertIn("source $scripts/constraints.sdc", script)
            self.assertIn("-or_seed $::env(ROUTE_SEED)", script)

        def commands(stage):
            return [line for line in v3.script(stage).decode().splitlines()
                    if not line.startswith("report_worst_slack ")]

        self.assertEqual(commands("hold"), [line.replace("hold_margin 0.27", "hold_margin 0.51")
                         .replace("hold_margin 0.22", "hold_margin 0.47") for line in commands("base")])

    def test_same_recovery_and_final_checks(self):
        legacy = Path(__file__).resolve().parents[1]/"scripts/ihp"
        new = read(common.LOCK_PATH)
        for d in ("fixed", "fixed2", "fixed3"):
            old = read(legacy/d/"flow.lock.json")
            for field in ("technology","binaries","tools","recovery","physical_gates",
                          "selection","order","clock_ns","routes"):
                self.assertEqual(old[field], new[field])
            for name in ("ihp/constraints.sdc", "ihp/timing.tcl"):
                self.assertEqual(old["platform"]["scripts"][name], new["platform"]["scripts"][name])
        for worker in ENGINES.values():
            for stage in ("base", "hold"):
                script = worker.script(stage).decode()
                self.assertIn("detailed_route", script)
                self.assertIn("if {![design_is_routed]}", script)
                self.assertIn("write_spef parasitics.spef", script)
                self.assertIn("hold_margin "+("0.22" if stage=="base" else "0.47"), script)
