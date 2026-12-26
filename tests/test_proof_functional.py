"""Proof batching tests with a real ModelSession ledger and synthetic tool bytes."""
from contextlib import redirect_stderr
import gzip
from importlib.util import module_from_spec, spec_from_file_location
import io
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.protocol import ProtocolError, digest, encode
from intuiarch.evidence import read


script = Path(__file__).resolve().parents[1]/"scripts"/"ihp"/"proof_functional.py"
spec = spec_from_file_location("proof_functional", script)
proof = module_from_spec(spec)
spec.loader.exec_module(proof)


class FunctionalProof(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rtl = self.root/"design.sv"
        self.rtl.write_text("module synthetic; endmodule\n")
        self.failed = set()
        self.enterContext(redirect_stderr(io.StringIO()))
        self.tools = self.enterContext(patch.object(proof, "installed_tools", return_value={"fake": "1"}))
        self.enterContext(patch.object(proof.judge, "views", return_value=({}, b"stubs")))
        self.enterContext(patch.object(proof.judge, "simulate", side_effect=self.simulate))
        self.elaborate = self.enterContext(patch.object(
            proof.judge, "elaborate", return_value=dict(status="PASS", detail="", modules=2)))
        self.tool = self.enterContext(patch.object(proof.judge, "execute", side_effect=self.execute))

    def execute(self, path, argv, seconds, out, err):
        out.write((path/"stimulus").read_bytes())
        return 0, False

    def simulate(self, session, p, raw, models, label, case):
        stimulus = encode([label, case["seed"]])
        result = session.call("test-"+label, ["fake-tool"], {"design.sv": raw, "stimulus": stimulus})
        self.assertEqual(result.stdout, stimulus)
        failed = (label, case["seed"]) in self.failed
        return dict(status="QOS_FAIL" if failed else "PASS", detail="deadline" if failed else "",
                    stimulus_sha256=digest(stimulus), trace_sha256=digest(result.stdout),
                    work=0 if failed else 2, cycles=15)

    def batch(self, name="proof", **kwargs):
        return proof.run("T02", self.rtl, self.root, self.root/name, **kwargs)

    def test_matrix_and_offline_integrity(self):
        summary = self.batch()
        self.assertEqual(summary["counts"], {"PASS": 46})
        self.assertEqual(summary["coverage"]["basic"]["passed"], 12)
        self.assertEqual(summary["coverage"]["directed"]["passed"], 2)
        slots = read(self.root/"proof/plan.json")["slots"]
        self.assertEqual([i for p, i in slots if p == "basic"], [0, 1, 123])
        self.assertEqual([i for p, i in slots if p.startswith("random_")], list(range(32)))
        self.tool.side_effect = self.tools.side_effect = AssertionError("tool execution during replay")
        self.assertEqual(summary, self.batch(offline=True))
        original = self.rtl.read_bytes()
        self.rtl.write_bytes(original+b"\n")
        with self.assertRaisesRegex(ProtocolError, "plan.json"):
            self.batch(offline=True)
        self.rtl.write_bytes(original)
        file = self.root/"proof/measurements/random_warps/7/evidence/0000-stdout.gz"
        file.write_bytes(gzip.compress(b"changed"))
        with self.assertRaisesRegex(ProtocolError, "outputs changed"):
            self.batch(offline=True)

    def test_legacy_import_and_standalone_replay(self):
        self.batch("previous")
        basic = self.root/"old/T02"
        stress = self.root/"sweep"
        current = self.root/"previous/measurements"
        for seed in ("0", "1", "123"):
            dest = basic/seed/"functional" if seed != "123" else basic/seed
            shutil.copytree(current/"basic"/seed, dest)
            report = read(dest/"report.json")
            report.pop("stress")
            for row in report["cases"].values():
                row.pop("stimulus_sha256")
            (dest/"report.json").write_bytes(encode(report))
        for label in proof.stress.profiles("T02"):
            shutil.copytree(current/label, stress/"T02"/label)
        self.tool.side_effect = AssertionError("compatible import must only replay")
        summary = self.batch(import_basic=basic, import_stress=stress)
        self.assertEqual(summary["origins"], {"imported": 37})
        shutil.rmtree(self.root/"old")
        shutil.rmtree(stress)
        self.assertEqual(summary, self.batch(offline=True))
        original = self.root/"proof/measurements/basic/0/original.json"
        original.write_text("{}")
        with self.assertRaisesRegex(ProtocolError, "import report changed"):
            self.batch(offline=True)

    def test_incompatible_import_and_failed_family(self):
        self.failed = {("tiles", 0), ("mul_before_ready", 0)}
        first = self.batch("previous")
        self.assertEqual(first["status"], "FAIL")
        self.assertEqual(first["counts"], {"QOS_FAIL": 2, "PASS": 44})
        self.assertEqual(len(read(self.root/"previous/defects.json")), 2)
        current = self.root/"previous/measurements"
        bad = current/"random_warps/3/evidence/0000-stdout.gz"
        bad.write_bytes(gzip.compress(b"corrupt"))
        report = current/"basic/1/report.json"
        report.write_bytes(encode(dict(read(report), source="0"*64)))
        self.tool.reset_mock()
        second = self.batch(import_basic=current/"basic", import_stress=current)
        self.assertEqual(second["origins"], {"imported": 35, "remeasured": 2})
        self.assertEqual(self.tool.call_count, 5)
        self.assertEqual(second["counts"], first["counts"])
        self.assertEqual(second, self.batch(offline=True))

    def test_elaboration_blocks_proof(self):
        self.elaborate.return_value = dict(status="MECHANISM_FAIL", detail="not connected")
        result = self.batch()
        self.assertEqual(result["counts"], {"PASS": 46})
        self.assertEqual(result["status"], "FAIL")
        defects = read(self.root/"proof/defects.json")
        self.assertEqual([d["name"] for d in defects], ["elaboration"]*3)
