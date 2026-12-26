"""Codex CLI boundary and Model port checks."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from intuiarch import codex
from intuiarch.contracts import TASKS, plugin
from intuiarch.interface import ports
from intuiarch.model import judge
from intuiarch.protocol import ProtocolError, jsonline


class Adapter(unittest.TestCase):
    def test_final_output_and_usage(self):
        events = [{"type": "thread.started"},
                  {"type": "item.completed", "item": {"type": "reasoning", "text": "unneeded"}},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "RTL"}},
                  {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3,
                                                       "cached_input_tokens": 1}}]
        result = codex.parse(b"".join(map(jsonline, events)))
        self.assertEqual(result["answer"], "RTL")
        self.assertNotIn("unneeded", str(result))
        self.assertEqual(result["usage"]["cached_input_tokens"], 1)
        self.assertEqual(result["status"], "OK")
        events.insert(2, {"type": "item.started", "item": {"type": "command_execution"}})
        self.assertEqual(codex.parse(b"".join(map(jsonline, events)))["status"], "TOOL_VIOLATION")
        for usage in ({}, dict(input_tokens=-1, output_tokens=0)):
            events[-1]["usage"] = usage
            with self.assertRaises(ProtocolError):
                codex.parse(b"".join(map(jsonline, events)))

    def test_replacements_are_atomic(self):
        patch_one = "<<<<<<< SEARCH\nblue\n=======\ngreen\n>>>>>>> REPLACE"
        self.assertEqual(codex.nominate(patch_one, "red\nblue\n", []), ("red\ngreen\n", None))
        for answer, previous in [(patch_one, "blue\nblue"), (patch_one + "\n" + patch_one, "blue"),
                                 ("REVERT C3", "red"), ("KEEP", "red"), ("", "")]:
            self.assertEqual(codex.nominate(answer, previous, []), (None, None))
        self.assertEqual(codex.nominate("```sv\nmodule q; endmodule\n```", "", [])[0],
                         "module q; endmodule\n")

    @unittest.skipUnless(shutil.which("yosys"), "needs Yosys")
    def test_top_ports(self):
        root = Path(self.enterContext(TemporaryDirectory()))

        def inspect(task, contract, source, replay=False):
            path = root / task
            if not replay:
                path.mkdir()
            ledger = judge.ModelSession(path, replay)
            result = judge.elaborate(ledger, contract, source.encode(), b"")
            ledger.finish()
            return result

        for task in TASKS:
            with self.subTest(task=task):
                contract = plugin(task)
                start = contract.SPEC.index("module " + contract.TOP + "(")
                header = contract.SPEC[start:contract.SPEC.index(");", start)+2]
                outputs = [name for name, (direction, _) in ports(contract).items()
                           if direction == "output"]
                source = "\n".join([header, "wire v; helper h(clk, v);",
                                    *(f"assign {name} = v;" for name in outputs),
                                    "endmodule", "module helper(input clk, output y);",
                                    "assign y = ~clk;", "endmodule", ""])
                valid = inspect(task, contract, source)
                self.assertEqual(valid["status"], "PASS", valid)
                self.assertEqual(inspect(task, contract, source, True), valid)
                bad = inspect(task + "-bad", contract, source.replace("clk", "clk2"))
                self.assertEqual(bad["status"], "MECHANISM_FAIL", bad)
                self.assertIn("clk", bad["detail"])
