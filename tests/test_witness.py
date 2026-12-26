"""A published feasibility statement must bind both halves to the same RTL."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

from intuiarch.contracts import plugin
from intuiarch.protocol import ProtocolError
from intuiarch.scoring import GATES

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts/ihp"))
import certify
import proof_long
sys.path.pop(0)


class Evidence(unittest.TestCase):
    def setUp(self):
        report = dict(task="T02",source="f"*64,status="PASS",seed=0)
        cases = {f:dict(work=2,cycles=10,trace_sha256="a"*64,stimulus_sha256="b"*64)
                 for f in plugin("T02").FAMILIES}
        self.proof = dict(report,coverage=dict(basic=dict(passed=12,planned=12)))
        self.ref = dict(report,cases=cases)
        self.lock = dict(report,hardware=dict(id="test-only",corner="TT",clock_ns=20))
        self.point = dict(status="PASS",gates=dict.fromkeys(GATES,True),setup_ns=0,hold_ns=0,
                          drc_violations=0,area=10,cells=30,macros={},manifest_sha256="1"*64,
                          families={f:[dict(seconds=2e-7,energy=4e-9,work=2,manifest_sha256="c"*64,
                                          activity=dict(duration_ns=200,clock_toggles=20,
                                                        instances=30,sram_instances=0),
                                          power=dict(total=dict(total_w=0.02),macro=dict(total_w=0),
                                                     annotated=1))] for f in cases})

    def result(self, **fields):
        return certify.summary("T02",self.proof,self.ref,self.lock,dict(self.point,**fields))

    def test_measured_units_and_no_score_or_target(self):
        report = self.result()
        self.assertEqual(report["scope"],"existence only")
        self.assertTrue({"reference","score","target"}.isdisjoint(report))
        for row in report["families"].values():
            self.assertEqual(row["throughput"],1e7)
            self.assertAlmostEqual(row["power"],0.02)
            self.assertEqual(row["latency_ns"],200)
        self.assertNotIn("latency_ns",next(iter(self.point["families"].values()))[0])

    def test_reject_any_gate_or_inconsistent_raw_timing(self):
        for k in GATES:
            with self.subTest(gate=k),self.assertRaises(ProtocolError):
                self.result(gates=self.point["gates"]|{k:False})
        for change in (dict(hold_ns=-0.001),dict(setup_ns=-0.002),dict(drc_violations=1),
                       dict(area=0),dict(families={}),dict(cells=31)):
            with self.assertRaises(ProtocolError):
                self.result(**change)

    def test_cross_design_or_observation_rejected(self):
        for k,v in (("source","e"*64),("seed",1),("task","T03")):
            with self.assertRaises(ProtocolError):
                certify.compare_cases(self.ref,self.ref|{k:v})
        old = deepcopy(self.ref)
        case = next(iter(old["cases"].values()))
        case.pop("stimulus_sha256")
        certify.compare_cases(self.ref,old)
        case["trace_sha256"]="d"*64
        with self.assertRaises(ProtocolError):
            certify.compare_cases(self.ref,old)
        self.ref["source"]="e"*64
        with self.assertRaises(ProtocolError):
            self.result()

    def test_tool_time_is_bounded_to_witness_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = proof_long.judge.TIMEOUT
            with self.assertRaises(RuntimeError):
                with proof_long.resources(root,False):
                    self.assertEqual(proof_long.judge.TIMEOUT,1200)
                    raise RuntimeError
            self.assertEqual(proof_long.judge.TIMEOUT,saved)
            with proof_long.resources(root,True):
                pass
            (root/"resources.json").write_bytes(b"{}")
            with self.assertRaises(ProtocolError),proof_long.resources(root,True):
                pass
