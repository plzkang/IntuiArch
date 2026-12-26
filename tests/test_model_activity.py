"""50 MHz annotation, strict SRAM pin coverage, and real driver reset windows."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from intuiarch.model import activity
from intuiarch.contracts import TASKS, plugin
from intuiarch.interface import ports


def waveform(scale="10ps", macro=False):
    ticks = {"1ns": 1, "10ps": 100, "1ps": 1000}[scale]
    lines = [f"$timescale {scale} $end", "$scope module tb $end", "$scope module dut $end",
             "$var wire 1 ! clk $end", "$var wire 1 ? data $end", "$scope module gate $end",
             "$var wire 1 ! CLK $end", "$var wire 1 ? D $end", "$upscope $end"]
    if macro:
        lines.append("$scope module mem $end")
        for pin in sorted(activity._SRAM_PINS):
            width = 6 if pin.endswith("_ADDR") else 64 if pin.endswith(("_DIN", "_DOUT", "_BM")) else 1
            ident = "!" if pin == "A_CLK" else pin
            lines.append(f"$var wire {width} {ident} {pin} $end")
        lines.extend(["$var wire 1 ? A_CLK_DELAY $end", "$scope module core $end",
                      "$var reg 1 ? hidden $end", "$upscope $end", "$upscope $end"])
    lines += ["$upscope $end", "$upscope $end", "$enddefinitions $end", "#0", "0!", "1?"]
    for t in range(5, 71, 5):
        lines.extend([f"#{t*ticks}", f"{t//5%2}!"])
        if t in (30, 40, 50, 55):
            lines.append(f"{int(t in (40, 55))}?")
    return "\n".join(lines)+"\n"


class ModelActivity(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.vcd = self.root/"gate.vcd"
        self.saif = self.root/"gate.saif"

    def convert(self, text, start=0, end=2):
        self.vcd.write_text(text)
        return activity.convert(self.vcd, self.saif, start, end)

    def test_scaled_time_and_transition_boundary(self):
        for scale in ("1ns", "10ps", "1ps"):
            info = self.convert(waveform(scale))
            data = self.saif.read_text()
            self.assertEqual(info["duration_ns"], 40)
            self.assertEqual(info["clock_toggles"], 4)
            self.assertIn("(TIMESCALE 1 ns) (DURATION 40)", data)
            for pin in ("clk", "CLK", "data", "D"):
                toggles = 4 if pin.lower() == "clk" else 2
                self.assertIn(f"({pin} (T0 20) (T1 20) (TX 0) (TZ 0) (TC {toggles}))", data)
        self.convert(waveform().replace("#4000\n0!\n1?", "#4000\n0!\n#4001\n1?"))
        self.assertIn("(D (T0 20020) (T1 19980)", self.saif.read_text())
        self.convert(waveform(), 1, 2)
        self.assertIn("(data (T0 0) (T1 20) (TX 0) (TZ 0) (TC 1))", self.saif.read_text())

    def test_macro_boundaries(self):
        report = self.convert(waveform(macro=True))
        text = self.saif.read_text()
        self.assertEqual(report["sram_instances"], 1)
        self.assertEqual(report["sram_pins"], 342)
        self.assertIn("(A_CLK (T0 20) (T1 20)", text)
        self.assertIn("(A_DOUT[63]", text)
        self.assertNotIn("hidden", text)
        self.assertNotIn("A_CLK_DELAY", text)

    def test_invalid_activity(self):
        for text in [waveform().replace("#3500", "#3499"), waveform().split("#5000")[0],
                     waveform().replace("10ps", "1ns"), waveform().replace("10ps", "1fs"),
                     waveform(macro=True).replace(" A_REN $end", " fake $end"),
                     waveform(macro=True).replace("64 A_DIN", "32 A_DIN")]:
            with self.assertRaises(ValueError):
                self.convert(text)
            self.assertFalse(self.saif.exists())
        for start, end in [(0, False), (0, 0), (-1, 1), (1.5, 2)]:
            with self.assertRaises(ValueError):
                self.convert(waveform(), start, end)

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_driver_windows(self):
        # Exercise the generated driver clocks with inert pins. This verifies the
        # capture offset independently of the positive transaction controls.
        for task in TASKS:
            with self.subTest(task=task):
                p = plugin(task)
                init = p.SPEC[p.SPEC.index("module "+p.TOP+"("):p.SPEC.index(");")+2]
                ties = "\n".join(f"assign {k}=0;" for k, v in ports(p).items() if v[0] == "output")
                probe = """
                  module probe(input CLK, RESET); endmodule
                """ + init + ties + """
                  probe u(clk,rst);
                  initial begin
                    $dumpfile("gate.vcd"); $dumpvars(2,tb.dut); #81 $finish(0);
                  end
                endmodule
                """
                tb = p.drive(p.make_case(p.FAMILIES[0], 5))
                (self.root/"tb.sv").write_text("`timescale 1ns/10ps\n"+probe+tb)
                for cmd in (["iverilog", "-g2012", "-s", "tb", "-o", "sim", "tb.sv"], ["vvp", "sim"]):
                    subprocess.run(cmd, cwd=self.root, check=True, timeout=30, stdout=subprocess.PIPE)
                events = [None]*(8 if task in TASKS[:4] else 9)
                if task == "T05":
                    events = [[(0,)*4]*4+[(6, 0, 0, 0)]+[(0,)*4]*4, []]
                start, end = p.activity_window(events)
                self.assertEqual((start, end), (0, 5))
                report = activity.convert(self.vcd, self.saif, start, end)
                self.assertEqual(report["duration_ns"], 100)
                self.assertIn("(RESET (T0 100) (T1 0)", self.saif.read_text())
