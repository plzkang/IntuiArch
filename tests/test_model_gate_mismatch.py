"""Verify complete and early mismatching gate transcripts with synthetic worker output."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.model.largegate import measure as gls
from intuiarch.protocol import ProtocolError, digest, encode
from intuiarch.evidence import read, sha


DIAGNOSTIC = b"largegate: incomplete clock\n"
EARLY = b"V 0 1 0 000\nV 2 X x xxx\nEND 98305\n"
EXPECTED = b"V 0 1 0 000\nEND 100004\n"


class GateTranscript(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.build, self.out = self.root/"build", self.root/"measurement"
        self.build.mkdir()
        self.task = "T09"
        self.family = gls.plugin(self.task).FAMILIES[0]
        self.folder = self.out/self.family
        self.code, self.expired = 0, False
        self.log = b"V 0 1 0 000\nV 2 X x xxx\nEND 100004\n"
        self.damaged_graph = False
        self.damaged_tb = False
        self.allow_sta = False
        self.launched = []
        for name in gls.NETLIST:
            (self.build/name).write_text(name)
        self.files = {f:gls.file_sha(self.build/f) for f in gls.NETLIST}
        self.physical = dict(status="PASS", manifest_sha256="e"*64, cells=1, macros={})
        self.report = dict(task=self.task, source="a"*64, seed=7, cases={
            f:dict(status="PASS", cycles=100000, work=1, trace_sha256=digest(EXPECTED))
            for f in gls.plugin(self.task).FAMILIES})
        self.enterContext(patch.object(gls, "PDK", ()))
        self.enterContext(patch.object(gls, "inputs", return_value=(
            self.report, self.physical, 1, self.files)))
        engine = dict(tools={k:"b"*64 for k in gls.TOOLS}, module="d"*64,
                      build=dict(command=gls.MODULE_BUILD, code=0))
        self.compile = self.enterContext(patch.object(gls, "compile_module", return_value=(b"vpi", engine)))
        self.worker = self.enterContext(patch.object(gls.hw, "run", side_effect=self.simulate))

    def simulate(self, path, command, timeout, env, log):
        label = log.split(".")[-2]
        self.launched.append(label)
        code, expired, output = 0, False, b""
        if label == "prepare":
            (path/"facade.sv").write_bytes(b"fixture")
            graph = dict(netlist_sha256="e"*64 if self.damaged_graph else self.files["netlist.v"],
                         cells_sha256=self.files["cells.v"], graph_sha256={"facade.sv":digest(b"fixture")},
                         instances=1, cells=dict(buffer=1), sram_instances=0, sram_pins=0, signals=2)
            (path/"graph.json").write_bytes(encode(graph))
        elif label == "gate":
            code, expired, output = self.code, self.expired, self.log
            if self.damaged_tb:
                (path/"tb.sv").write_text("changed")
            if code == 0:
                info = dict(instances=1, sram_instances=0, sram_pins=0, duration_ns=2000000,
                            clock_toggles=200000, recorded_pin_ns=4000000, unknown_pin_ns=0)
                (path/"events.json").write_bytes(encode(info))
                (path/"events.saif").write_bytes(
                    b'(SAIFILE (SAIFVERSION "2.0") (DIRECTION "backward") (DIVIDER /)\n'
                    b'(TIMESCALE 1 ns) (DURATION 2000000) (INSTANCE dut\n(NET\n'
                    b'(clk (T0 1000000) (T1 1000000) (TX 0) (TZ 0) (TC 200000))\n)\n'
                    b'(INSTANCE buf\n(NET\n(X (T0 2000000) (T1 0) (TX 0) (TZ 0) (TC 0))\n))\n))\n')
        elif label == "sta" and self.allow_sta:
            for suffix in (".power.rpt", ".activity.rpt"):
                (path/(env["FAMILY"]+suffix)).write_bytes(b"fixture")
        elif label != "compile":
            self.fail("attempted power measurement on mismatching output")
        (path/log).write_bytes(output)
        return dict(code=code, expired=expired, timeout=timeout, log=log, command=command)

    def measure(self, offline=False):
        return gls.measure(self.task, self.root, self.build, self.root/"unused.json", self.out,
                           offline=offline)

    def assert_replay(self):
        result = self.measure()
        self.assertEqual(self.launched, ["prepare", "compile", "gate"])
        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(result, read(self.out/"route.json"))
        self.assertNotIn("families", result)
        manifest = read(self.folder/"manifest.json")
        self.assertEqual(result["manifest_sha256"], sha(manifest))
        self.assertEqual((self.folder/(self.family+".gate.log")).read_bytes(), self.log)
        worker = read(self.folder/"worker.json")
        self.assertEqual(worker["trace"], digest(self.log))
        self.assertEqual(worker["commands"][-1]["code"], self.code)
        self.assertNotIn(self.family+".sta.log", manifest["files"])
        self.assertEqual("events.json" in manifest["files"], self.code == 0)
        self.assertEqual(self.family+".saif" in manifest["files"], self.code == 0)
        self.worker.reset_mock()
        self.compile.reset_mock()
        self.assertEqual(self.measure(True), result)
        self.worker.assert_not_called()
        self.compile.assert_not_called()

    def test_gate_log_mismatch_retains_activity_and_replays(self):
        self.assert_replay()
        (self.folder/(self.family+".gate.log")).write_bytes(EXPECTED)
        with self.assertRaisesRegex(ProtocolError, "native evidence changed"):
            self.measure(True)

    def test_early_numbered_end_preserves_interleaved_diagnostic_and_unknowns(self):
        self.code = 1
        self.log = EARLY[:9]+DIAGNOSTIC+EARLY[9:]
        self.assert_replay()
        # A fresh hash of the changed worker alone cannot establish success.
        path = self.folder/"worker.json"
        worker = read(path)
        worker["commands"][-1]["code"] = 0
        path.write_bytes(encode(worker))
        manifest = read(self.folder/"manifest.json")
        manifest["files"]["worker.json"] = digest(path.read_bytes())
        (self.folder/"manifest.json").write_bytes(encode(manifest))
        with self.assertRaisesRegex(ProtocolError, "inconsistent gate worker"):
            self.measure(True)

    def test_exit_one_needs_a_complete_early_trace(self):
        self.code = 1
        for bad in (EARLY, DIAGNOSTIC, DIAGNOSTIC*2+EARLY, DIAGNOSTIC+b"END 12\n",
                    DIAGNOSTIC+EARLY+b"error\n", DIAGNOSTIC+EARLY[:-1],
                    DIAGNOSTIC+b"other: failure\n"+EARLY,
                    DIAGNOSTIC+b"V 0 1 x xxx\nV 0 1 x xxx\nEND 2\n",
                    DIAGNOSTIC+b"V 1 1 x xxx\nEND 1\n",
                    DIAGNOSTIC+b"V 0 x 1 xxx\nEND 3\nEND 4\n",
                    DIAGNOSTIC+EARLY.replace(b"98305", b"0"),
                    DIAGNOSTIC+EARLY.replace(b"98305", b"100000"),
                    DIAGNOSTIC+EARLY.replace(b"98305", b"100004")):
            self.log = bad
            with self.subTest(log=bad), self.assertRaises(RuntimeError):
                self.measure()
        self.assertFalse((self.out/"route.json").exists())

    def test_other_worker_errors_remain_blocking(self):
        self.log = DIAGNOSTIC+EARLY
        for self.code, self.expired in ((2, False), (1, True), (-9, False)):
            with self.subTest(code=self.code), self.assertRaises(RuntimeError):
                self.measure()
        self.assertFalse((self.out/"route.json").exists())

    def test_driver_or_graph_change_cannot_be_charged_to_design(self):
        self.code, self.log = 1, DIAGNOSTIC+EARLY
        self.damaged_tb = True
        with self.assertRaisesRegex(ProtocolError, "driver changed"):
            self.measure()
        self.damaged_tb = False
        self.damaged_graph = True
        with self.assertRaisesRegex(ProtocolError, "input graph changed"):
            self.measure()
        self.assertFalse((self.out/"route.json").exists())

    def test_equal_trace_still_requires_the_original_oracle(self):
        self.log = EXPECTED
        with self.assertRaisesRegex(ProtocolError, "functional check"):
            self.measure()
        self.assertFalse((self.out/"route.json").exists())

    def test_verified_output_still_reaches_all_four_power_samples(self):
        self.log, self.allow_sta = EXPECTED, True
        p = gls.plugin(self.task)
        approved = dict(status="PASS", cycles=100000, work=1)
        power = dict(total=dict(total_w=0.01))
        with (patch.object(p, "check", return_value=approved) as check,
              patch.object(gls, "analyze", return_value=power)):
            result = self.measure()
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(set(result["families"]), set(p.FAMILIES))
            self.assertEqual(self.launched, ["prepare", "compile", "gate", "sta"]*4)
            self.worker.reset_mock()
            self.assertEqual(result, self.measure(True))
            self.worker.assert_not_called()
            self.assertEqual(check.call_count, 8)
