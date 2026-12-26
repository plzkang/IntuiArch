"""Gated-clock route selection, live Icarus and replay with synthetic STA data."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.model import activity
from intuiarch.model.largegate import gated, measure as gls
from intuiarch.protocol import ProtocolError, digest, encode
from intuiarch.evidence import read

NETLIST = r"""module dut(input clk, input enable, output gclk);
  sg13g2_and2_1 \lane[0].gate (.A(clk), .B(enable), .X(gclk));
endmodule
"""
CELLS = "module sg13g2_and2_1(input A, B, output X); assign X = A & B; endmodule\n"
DRIVER = """module tb;
reg clk = 0, enable = 0;
wire gclk;
dut dut(.*);
always #5 clk = ~clk;
initial begin
  #30 enable = 1;
  #10 enable = 0;
  #11 $display("END 2");
  $finish(0);
end
endmodule
"""


class GatedClock(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.build, self.out = self.root/"build", self.root/"power"
        self.build.mkdir()
        files = {"timing.rpt": "Path Group: clk\nPath Group: gated clock\n",
                 "netlist.v": NETLIST, "cells.v": CELLS, "parasitics.spef": ""}
        for name, body in files.items():
            (self.build/name).write_text(body)
        self.p = gls.plugin("T02")
        self.first = self.p.FAMILIES[0]
        self.physical = dict(status="PASS", cells=1, gates={"setup":True, "hold":True},
                             macros={}, manifest_sha256="a"*64)
        self.report = dict(task="T02", source="b"*64, seed=7, cases={
            f: dict(status="PASS", work=1, cycles=2, trace_sha256=digest(b"END 2\n"))
            for f in self.p.FAMILIES})
        self.enterContext(patch.object(gls, "inputs", return_value=(
            self.report, self.physical, 1, {f:digest(t.encode()) for f,t in files.items()})))
        self.enterContext(patch.object(gls, "PDK", ()))
        self.enterContext(patch.object(gls, "tool_hashes", return_value=dict.fromkeys(gls.TOOLS, "e"*64)))
        self.compile = self.enterContext(patch.object(gls, "compile_module", side_effect=AssertionError))
        self.enterContext(patch.object(gls.hw, "views", return_value=({}, b"")))
        self.enterContext(patch.object(self.p, "drive", return_value=DRIVER))
        self.enterContext(patch.object(self.p, "observe", side_effect=lambda s: [s]))
        self.enterContext(patch.object(self.p, "check", return_value=dict(status="PASS", cycles=2, work=1)))
        self.enterContext(patch.object(self.p, "activity_window", return_value=(0,2)))
        self.run_tool = self.enterContext(patch.object(gls.hw, "run", side_effect=self.simulate))

    def measure(self, offline=False):
        return gls.measure("T02", self.root, self.build, self.root/"unused", self.out, offline=offline)

    def simulate(self, path, command, timeout, env, log):
        if command[0] == "sta":
            family = env["FAMILY"]
            (path/(family+".activity.rpt")).write_text("saif 3\nunannotated 0\n")
            (path/(family+".power.rpt")).write_text("Macro 0 0 0 0\nTotal 0.1 0.1 0.1 0.3\n")
            (path/log).write_text("COVERAGE_OK 1\nworst slack min 0.1\nworst slack max 1\nINTUIARCH_STA_DONE\n")
        else:
            self.assertIn(command[0], ("iverilog","vvp"))
            result = subprocess.run(command, cwd=path, capture_output=True, timeout=15, check=True)
            (path/log).write_bytes(result.stdout)
        return dict(code=0, expired=False, log=log, command=command, timeout=timeout)

    def test_only_exact_gated_group_uses_direct_engine(self):
        for text in ("Path Group: clk", "Path Group: gated clock 2", "warning Path Group: gated clock"):
            (self.build/"timing.rpt").write_text(text)
            with self.assertRaises(AssertionError):
                self.measure()
        self.assertEqual(self.compile.call_count, 3)
        self.run_tool.assert_not_called()

    def test_reject_incomplete_layout_or_netlist(self):
        self.physical["gates"]["setup"] = False
        with self.assertRaisesRegex(ProtocolError, "unclosed layout"):
            self.measure()
        self.physical["gates"]["setup"] = True
        self.physical["cells"] = 2
        with self.assertRaisesRegex(ProtocolError, "incomplete gate netlist"):
            self.measure()
        self.run_tool.assert_not_called()

    def test_duplicate_flat_instance_rejected(self):
        scope = "$scope module lane[0].gate $end\n"
        text = "$scope module tb $end\n$scope module dut $end\n" + scope + "$upscope $end\n" + scope
        with self.assertRaisesRegex(ValueError, "duplicate or ambiguous"):
            activity._header(iter(text.splitlines()))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_icarus_activity_and_replay(self):
        result = self.measure()
        self.compile.assert_not_called()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(self.run_tool.call_count, 12)
        self.assertEqual(read(self.out/"measurement.json")["engine"]["protocol"], "intuiarch.direct-icarus/v1")
        self.assertEqual(result["families"].keys(), set(self.p.FAMILIES))
        info = result["families"][self.first][0]["activity"]
        self.assertEqual((info["clock_toggles"], info["duration_ns"]), (4,40))
        saif = self.out/self.first/(self.first+".saif")
        self.assertIn("(X (T0 30) (T1 10) (TX 0) (TZ 0) (TC 2))", saif.read_text())
        self.assertEqual(gated.instances(self.build, self.physical), {"lane[0].gate"})
        with self.assertRaisesRegex(ProtocolError, "wrong annotated cell"):
            gls.audit_saif(saif, info, cells={"other"})
        self.run_tool.reset_mock()
        with patch.object(gls, "tool_hashes", side_effect=AssertionError):
            self.assertEqual(result, self.measure(True))
        self.run_tool.assert_not_called()
        saif.write_text(saif.read_text().replace("lane[0]", "lane[1]"))
        with self.assertRaisesRegex(ProtocolError, "native evidence changed"):
            self.measure(True)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_gate_mismatch_never_collects_power(self):
        self.report["cases"][self.first]["trace_sha256"] = digest(b"END 1\n")
        result = self.measure()
        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(result, self.measure(True))
        self.assertEqual(self.run_tool.call_count, 2)
        self.assertNotIn("families", result)
        worker = self.out/self.first/"worker.json"
        data = read(worker)
        data["commands"][-1]["code"] = 1
        worker.write_bytes(encode(data))
        manifest = read(worker.parent/"manifest.json")
        manifest["files"]["worker.json"] = digest(worker.read_bytes())
        (worker.parent/"manifest.json").write_bytes(encode(manifest))
        with self.assertRaisesRegex(ProtocolError, "inconsistent direct worker"):
            self.measure(True)
