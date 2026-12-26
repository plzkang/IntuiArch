import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from intuiarch.model.activity import convert

HERE = Path(__file__).resolve().parents[1]/"scripts"/"ihp"/"observer"


@unittest.skipUnless(all(shutil.which(t) for t in ("g++","iverilog","iverilog-vpi","vvp")),
                     "requires the optional Icarus VPI development tools")
class ObserverTest(unittest.TestCase):
    def test_direct_matches_waveform_and_rejects_short_window(self):
        module = importlib.util.spec_from_file_location("observer", HERE/"replay.py")
        observer = importlib.util.module_from_spec(module)
        module.loader.exec_module(observer)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            observer.build(path)
            def run(*command, check=True):
                return subprocess.run(command, cwd=path, check=check, timeout=30, capture_output=True)
            run("iverilog","-g2012","-s","tb","-o","micro",HERE/"micro.v")
            run("vvp","-n","micro")
            args = ["vvp","-n","-M"+tmp,"-msaif","micro","-none","+intuiarch_begin=1"]
            run(*args,"+intuiarch_end=4")
            baseline = convert(path/"base.vcd",path/"vcd.saif",1,4)
            self.assertEqual(baseline,json.loads((path/"vpi.json").read_text()))
            output = (path/"vpi.saif").read_bytes()
            self.assertEqual(output,(path/"vcd.saif").read_bytes())
            self.assertIn(b"(TIMESCALE 1 ps)",output)
            self.assertIn(b"(TX 5000) (TZ 24500)",output)
            short = run(*args,"+intuiarch_end=40",check=False)
            self.assertNotEqual(short.returncode,0)
            self.assertIn(b"short activity window",short.stderr)
