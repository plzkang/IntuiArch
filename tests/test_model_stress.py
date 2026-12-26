"""Coverage, isolation from timing, and repeatable failure evidence."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from intuiarch.model import control, judge, stress
from intuiarch.contracts import TASKS, plugin
from intuiarch.protocol import ProtocolError


class DiagnosticTests(unittest.TestCase):
    def test_every_domain_has_directed_and_random_inputs(self):
        locked = control.code_lock()
        for task in TASKS:
            p = plugin(task)
            names = stress.profiles(task)
            self.assertIn("model/"+Path(stress.suite(task).__file__).name,locked)
            self.assertGreaterEqual(len(names),2)
            for name,base in names.items():
                case = stress.stimulus(task,name,17)
                self.assertIn(base,p.FAMILIES)
                self.assertEqual(case["family"],base)
                if not name.startswith("random_"):
                    self.assertEqual(case,stress.stimulus(task,name,6))
        with self.assertRaisesRegex(ProtocolError,"profile"):
            stress.stimulus("T03","unregistered",0)

    def test_ppa_windows_cannot_include_stress(self):
        task = "T05"
        names = list(stress.profiles(task))
        normal = list(plugin(task).FAMILIES)
        def simulate(session,p,raw,models,label,case):
            seen.append(label)
            return dict(status="PASS",cycles=1,work=1)
        with (patch.object(judge,"simulate",side_effect=simulate),
              patch.object(judge,"views",return_value=({},b"")),
              patch.object(judge,"elaborate",return_value={"status":"PASS"})):
            for include in (False,True):
                seen = []
                result = judge.acceptance(None,task,b"module test;endmodule",7,None,stress=include)
                self.assertEqual(list(result["cases"]),normal)
                self.assertEqual(list(result["stress"]),names if include else [])
                self.assertEqual(seen,normal+(names if include else []))

    def test_stress_can_reject_before_physical_measurement(self):
        def fail_corner(session,p,raw,models,label,case):
            return dict(status="QOS_FAIL" if label=="tenant_burst" else "PASS")
        with (patch.object(judge,"simulate",side_effect=fail_corner),
              patch.object(judge,"views",return_value=({},b"")),
              patch.object(judge,"elaborate",side_effect=AssertionError)):
            result = judge.acceptance(None,"T05",b"module test;endmodule",1,None,stress=True)
            self.assertEqual(result["status"],"QOS_FAIL")
            self.assertEqual(len(result["cases"]),4)
            self.assertEqual(set(result["stress"]),{"tenant_burst"})

    def test_matrix_replay_and_drift(self):
        with TemporaryDirectory() as tmp, patch.object(stress,"installed_tools",return_value={}):
            work = Path(tmp)
            root,rtl,tech = work/"results",work/"design.sv",work/"tech"
            tech.mkdir()
            rtl.write_text("initial begin end")
            result = stress.run(root,tech,{"T02":rtl},seed=37,count=3)
            self.assertEqual(result["counts"],{"COMPILE_FAIL":5})
            self.assertEqual([r["seed"] for r in result["rows"]],[0,0,37,38,39])
            replay = stress.run(root,tech,{"T02":rtl},seed=37,count=3,offline=True)
            self.assertEqual(result,replay)
            with self.assertRaisesRegex(ProtocolError,"plan"):
                stress.run(root,tech,{"T02":rtl},seed=38,count=3)
            rtl.write_text("module different;endmodule")
            with self.assertRaisesRegex(ProtocolError,"plan"):
                stress.run(root,tech,{"T02":rtl},seed=37,count=3,offline=True)
