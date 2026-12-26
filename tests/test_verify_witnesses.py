"""Synthetic bundles exercise selection, recipe hashes and read-only delegation."""
from contextlib import redirect_stderr
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.protocol import ProtocolError, digest, encode
from intuiarch.evidence import read, sha

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts/ihp"))
import verify_witnesses as verify
sys.path.pop(0)


class Bundles(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.bundle, self.tech = root/"bundle", root/"ihp"
        self.bundle.mkdir()
        self.tech.mkdir()
        self.enterContext(redirect_stderr(io.StringIO()))
        self.certify = self.enterContext(patch.object(verify.certify, "certify", side_effect=self.replay))
        self.review = self.enterContext(patch.object(verify.review_cases, "run", side_effect=self.probe))

    def populate(self, task, native=True, legacy=False):
        root = self.bundle/task
        (root/"checks").mkdir(parents=True)
        (root/"design.sv").write_text("// fixture "+task)
        source = verify.file_sha(root/"design.sv")
        base = root/"recipe/src/intuiarch"

        def archived(filename):
            path = base/filename
            path.parent.mkdir(parents=True, exist_ok=True)
            # The historical files are never imported, even if not valid Python.
            path.write_text("ARCHIVED, NEVER EXECUTE "+filename)
            return verify.file_sha(path)

        hardware = dict(driver=archived("model/hardware.py"), converter=archived("vcd.py"),
                        scripts={"flow/run.sh": archived("model/flow/run.sh")})
        lock = dict(task=task, source=source, hardware=hardware)
        if legacy:
            lock["code"] = {"model/judge.py": archived("model/judge.py")}
        else:
            lock["recipe"] = verify.file_sha(verify.HERE/"route_proof.py")
        if native:
            layout = root/"native/sources"/task/source
        else:
            layout = root/"layout"
            (root/"power").mkdir()
            (root/"cases.json").write_text("{}")
        layout.mkdir(parents=True)
        path = layout/"implementation.json"
        path.write_bytes(encode(lock))
        coverage = {k: dict(passed=n, planned=n) for k, n in
                    (("basic", 12), ("directed", 2 if task in ("T02", "T07") else 1), ("random", 32))}
        witness = dict(status="PASS", task=task, source=source, platform="test",
                       coverage=coverage, families=dict.fromkeys("abcd"), implementation_sha256=sha(lock),
                       setup_ns=.01, hold_ns=.02, measurement_hz=50000000, area_um2=50, drc_violations=0)
        (root/"witness.json").write_bytes(encode(witness))
        if task in verify.review_cases.PROBES:
            (root/"review").mkdir()
        return path

    def replay(self, task, tech, rtl, functional, output, offline, **options):
        root = self.bundle/task
        self.assertIs(offline, True)
        self.assertEqual((tech, rtl, functional, output),
                         (self.tech, root/"design.sv", root/"checks", root/"witness.json"))
        self.assertEqual(options, dict(native_batch=root/"native") if (root/"native").is_dir()
                         else dict(implementation=root/"layout", report=root/"cases.json",
                                   measured=root/"power"))
        return read(output)

    def probe(self, task, rtl, tech, batch, offline):
        self.assertIs(offline, True)
        self.assertEqual(batch, self.bundle/task/"review")
        return dict(task=task, source=verify.file_sha(rtl), result={"status": "PASS"},
                    case=verify.review_cases.PROBES[task].__name__)

    def test_full_read_only_replay(self):
        for task in verify.TASKS:
            self.populate(task, native=task != "T10", legacy=task in ("T04", "T08"))

        def snapshot():
            return {p: digest(p.read_bytes()) if p.is_file() else None for p in self.bundle.rglob("*")}

        before = snapshot()
        result = verify.run(self.bundle, self.tech)
        self.assertEqual(snapshot(), before)
        self.assertEqual(result["passed"], list(verify.TASKS))
        self.assertTrue(result["full_bundle"])
        self.assertEqual((result["functional_cases"], result["review_cases"], result["gate_families"]),
                         (542, 3, 48))
        self.assertEqual(self.certify.call_count, 12)
        self.assertEqual(self.review.call_count, 3)
        self.assertNotIn(b'"score"', encode(result))
        for row in result["rows"]:
            self.assertEqual(row["witness_sha256"], verify.file_sha(self.bundle/row["task"]/"witness.json"))

    def test_default_needs_every_task_and_selection_is_explicit(self):
        self.populate("T01")
        self.populate("T10", native=False)
        (self.bundle/"T01/review").rmdir()
        for selection in (None, [], ["T10", "T10"], ["T13"], ["T01"]):
            with self.subTest(selection=selection), self.assertRaises(ProtocolError):
                verify.run(self.bundle, self.tech, selection)
        self.certify.assert_not_called()
        result = verify.run(self.bundle, self.tech, ["T10"])
        self.assertEqual(result["passed"], ["T10"])
        self.assertFalse(result["full_bundle"])
        self.assertEqual(result["review_cases"], 0)
        self.review.assert_not_called()

    def test_recipe_tampering_and_redirection(self):
        lock = self.populate("T04", legacy=True)
        base = self.bundle/"T04/recipe/src/intuiarch"
        for name in ("model/hardware.py", "model/flow/run.sh", "vcd.py", "model/judge.py"):
            file = base/name
            original = file.read_bytes()
            file.write_bytes(original+b" changed")
            with self.subTest(name=name), self.assertRaises(ProtocolError):
                verify.run(self.bundle, self.tech, ["T04"])
            file.write_bytes(original)
        previous = read(lock)
        for change in ({"recipe": "0"*64}, {"code": {"../wrong": "a"*64}}):
            lock.write_bytes(encode(previous | change))
            with self.assertRaises(ProtocolError):
                verify.run(self.bundle, self.tech, ["T04"])
        lock.write_bytes(encode(previous))
        file = base/"model/judge.py"
        original = base/"same-bytes"
        file.rename(original)
        file.symlink_to(original)
        with self.assertRaisesRegex(ProtocolError, "redirected"):
            verify.run(self.bundle, self.tech, ["T04"])
        self.certify.assert_not_called()

    def test_mixed_methods_and_failed_review(self):
        self.populate("T02")
        power = self.bundle/"T02/power"
        power.mkdir()
        with self.assertRaisesRegex(ProtocolError, "mixed"):
            verify.run(self.bundle, self.tech, ["T02"])
        power.rmdir()
        self.review.side_effect = lambda *a, **kw: self.probe(*a, **kw) | {"result": {"status": "QOS_FAIL"}}
        with self.assertRaisesRegex(ProtocolError, "failed review"):
            verify.run(self.bundle, self.tech, ["T02"])
