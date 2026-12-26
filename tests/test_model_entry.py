"""Check the user-facing mode, the provider example and Codex shorthand."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from intuiarch import cli
from intuiarch.model import control, providers

EXAMPLE = Path(__file__).resolve().parents[1]/"examples"/"model-providers.json"


class Entry(unittest.TestCase):
    def call(self, *args):
        out = StringIO()
        with patch.object(sys, "argv", ["intuiarch", *args]), redirect_stdout(out):
            self.assertEqual(cli.main(), 0)
        return json.loads(out.getvalue())

    def test_task_inventory_and_entry_points(self):
        tasks = [f"T{i:02}" for i in range(1, 13)]
        self.assertEqual(list(control.TASKS), tasks)
        self.assertEqual(sorted(self.call("model", "stress")), tasks)
        parser = cli.cli()
        self.assertEqual(parser.prog, "intuiarch")
        for task in tasks:
            packet = self.call("model", "spec", task)
            self.assertEqual(packet["task"], task)
            self.assertNotIn("starter_files", packet)
            self.assertNotIn("seed", packet)
            self.assertEqual(len(set(packet["families"])), 4)
            self.assertIn("// INTUIARCH_PREDICT ", packet["spec"])
        for cmd in ("list", "spec", "example", "grade", "replay", "rescore", "demo",
                    "manifest", "export", "pack", "evaluate", "suite", "trial", "adjudicate",
                    "score", "verify", "asic", "ppa", "doctor", "full"):
            with self.subTest(cmd=cmd), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    parser.parse_args([cmd, "--help"])
                self.assertEqual(exc.exception.code, 2)

    def test_only_model_is_available(self):
        parser = cli.cli()
        self.assertIn("{model}", parser.format_help())
        with patch.object(providers, "versions", side_effect=AssertionError("unexpected CLI probe")):
            self.assertEqual(self.call("model", "providers", str(EXAMPLE)),
                             dict(mode="model", versions={},
                                  systems=["codex-a", "claude-a", "google-a", "deepseek-a", "api-a"]))
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.cli().parse_args(["agent"])

    def test_init_options(self):
        prefix = ["model", "init", "--batch", "out", "--tech", "tech", "--sram", "sram.json"]
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.cli().parse_args(prefix)
        single = cli.cli().parse_args(prefix + ["--model", "example", "--effort", "max"])
        self.assertEqual((single.model, single.effort), (["example"], "max"))
        args = cli.cli().parse_args(prefix + ["--model", "a", "--model", "b"])
        self.assertEqual(args.model, ["a", "b"])
        self.assertIsNone(args.providers)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.cli().parse_args(prefix + ["--providers", str(EXAMPLE), "--model", "a"])
        args = cli.cli().parse_args(prefix + ["--providers", str(EXAMPLE), "--effort", "high"])
        with self.assertRaisesRegex(ValueError, "effort"):
            cli.dispatch(args)
