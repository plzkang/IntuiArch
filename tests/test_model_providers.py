"""Exercise Model batch locking, dispatch and replay without live accounts."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.model import control, model_api, model_cli
from intuiarch.protocol import encode
from intuiarch.evidence import read, sha


LOCAL = dict(id="local", provider="api", model="org/local",
             base_url="http://localhost:1234/v1", key_env=None)
REMOTE = dict(id="remote", provider="api", model="org/remote",
              base_url="https://example.test/v1", key_env="INTUIARCH_TEST_REMOTE_KEY")


class ModelProviders(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.batch = self.root/"batch"
        self.tech = self.root/"tech"
        self.tech.mkdir()
        (self.tech/"lib").write_text("library")
        self.macros = self.root/"sram.json"
        self.macros.write_bytes(encode(dict(technology=control.technology(self.tech),
            cells={str(i): dict(functional=True, corners=[1, 2, 3]) for i in range(4)})))
        self.enterContext(patch("intuiarch.model.hardware.platform", return_value={"test": 1}))
        self.enterContext(patch("intuiarch.model.common.validate"))
        self.enterContext(patch("intuiarch.model.technology_card.build", return_value={"test": 1}))
        self.enterContext(patch("intuiarch.model.technology_card.render", return_value="TEST CARD"))
        self.enterContext(patch.object(control, "installed_tools", return_value={}))
        self.enterContext(patch.object(control, "measure", return_value=dict(
            status="PASS", cases={}, budget={"tool_seconds": 1.0})))
        for name in ("version", "invoke"):
            self.enterContext(patch.object(control.codex, name, side_effect=AssertionError("unexpected Codex call")))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(REMOTE["key_env"], None)

    def freeze(self, configs):
        path = self.root/"providers.json"
        path.write_bytes(encode(configs))
        lock = control.freeze(self.batch, self.tech, self.macros, providers_file=path)
        path.unlink()  # Reconstruct only from the committed systems, never from local configuration.
        plan = control.load(self.batch, self.tech, live=True)
        self.assertEqual(sha(plan), lock)
        self.assertEqual(plan["mode"], "model")
        self.assertEqual(plan["models"], [cfg["id"] for cfg in configs])
        self.assertEqual(len(list(control.slots(plan, "trials"))), 36 * len(configs))
        return plan

    def exercise(self, plan, cfg, offset):
        slot = ("trials", cfg["id"], "T01", "1")
        names = control.public_packet(self.batch, slot[2])["families"]
        estimates = [dict(area_um2=12000+offset+n, fmax_mhz=100,
                          families={k: dict(throughput=53, power_w=.013, latency_ns=38) for k in names})
                     for n in range(5)]
        replies = [dict(status="OK", tools=[], wall_ms=300, usage=dict(input_tokens=40, output_tokens=15),
                        answer="// INTUIARCH_PREDICT "+json.dumps(prediction)+"\n"+
                               ("KEEP" if n else "module d; endmodule"))
                   for n, prediction in enumerate(estimates)]
        active, other = (model_api, model_cli) if cfg["provider"] == "api" else (model_cli, model_api)
        with (patch.object(active, "invoke", side_effect=replies) as dispatch,
              patch.object(other, "invoke", side_effect=AssertionError("wrong provider"))):
            seal = control.trajectory(self.batch, self.tech, plan, slot)
        self.assertFalse(seal["infra"])
        self.assertEqual(dispatch.call_count, 5)
        directory = control.location(self.batch, slot)
        for n, call in enumerate(dispatch.call_args_list):
            system, message, seconds = call.args
            self.assertEqual(system["provider"], cfg["provider"])
            self.assertEqual(system["model"], cfg["model"])
            self.assertEqual(seconds, 1200)
            self.assertIn("20 minutes (1200 seconds)", message)
            self.assertIn(f"IntuiArch Model. Window C{n} of C0-C4.", message)
            self.assertNotIn(REMOTE["key_env"], message)
            lines = [json.loads(line) for line in message.splitlines() if '"估计PPA"' in line]
            self.assertEqual(lines, [{"估计PPA": estimates[n-1]}] if n else [])
            saved = read(directory/f"C{n}"/"prediction.json")
            self.assertEqual(saved["prediction"], dict(status="VALID", **estimates[n]))
            request = read(directory/f"C{n}"/"0"/"request.json")
            self.assertEqual(request["system"], sha(plan["systems"][cfg["id"]]))
        return slot, seal

    def replay(self, slots):
        with (patch.object(model_cli, "version", side_effect=AssertionError),
              patch.object(model_cli, "invoke", side_effect=AssertionError),
              patch.object(model_api, "invoke", side_effect=AssertionError)):
            plan = control.load(self.batch, self.tech, live=False)
            for slot, seal in reversed(slots):
                self.assertEqual(control.trajectory(self.batch, self.tech, plan, slot, offline=True), seal)

    def test_api_only_without_cli_or_credentials(self):
        with patch.object(model_cli, "version", side_effect=AssertionError):
            plan = self.freeze([LOCAL, REMOTE])
            with (patch.object(control, "ProcessPoolExecutor", side_effect=AssertionError),
                  self.assertRaisesRegex(ValueError, REMOTE["key_env"])):
                control.collect(self.batch, self.tech, "trials")
            self.assertFalse((self.batch/"trials").exists())
            slots = [self.exercise(plan, cfg, i*100) for i, cfg in enumerate((LOCAL, REMOTE))]
        self.replay(slots)

    def test_mixed_routing_and_cli_version_lock(self):
        configs = [LOCAL] + [dict(id=f"cli{i}", provider=name, model=f"example-{i}")
                             for i, name in enumerate(("claude-code", "antigravity", "dsh"))]
        with patch.object(model_cli, "version", return_value="1.2.3"):
            plan = self.freeze(configs)
            slots = [self.exercise(plan, cfg, i*100) for i, cfg in enumerate(configs)]
        with (patch.object(model_cli, "version", return_value="1.2.4"),
              self.assertRaises(ValueError)):
            control.load(self.batch, self.tech, live=True)
        self.replay(slots)

    def test_unsafe_configuration_is_rejected_before_batch_creation(self):
        for invalid in (dict(REMOTE, id="local"), dict(REMOTE, id="../elsewhere"),
                        dict(REMOTE, api_key="do-not-persist"), dict(REMOTE, provider="unsupported")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    self.freeze([LOCAL, invalid])
                self.assertFalse(self.batch.exists())

    def test_mixed_cli_environment_filters_other_provider_keys(self):
        configs = [REMOTE] + [dict(id=name, provider=name, model="example")
                             for name in ("dsh", "claude-code", "antigravity", "codex")]
        credentials = {"dsh": "DEEPSEEK_API_KEY", "claude-code": "ANTHROPIC_API_KEY",
                       "antigravity": "GEMINI_API_KEY", "codex": "OPENAI_API_KEY"}
        keys = set(credentials.values()) | {REMOTE["key_env"]}
        with (patch.dict(os.environ, {key: "private-value" for key in keys}),
              patch.object(model_cli, "version", return_value="1.2.3"),
              patch.object(control.codex, "version", return_value="codex-cli 1.2.3")):
            plan = self.freeze(configs)
            self.assertNotIn("private-value", str(plan))
            dispatch = control.providers.dispatcher(plan["systems"])
            for name, key in credentials.items():
                adapter = control.codex if name == "codex" else model_cli
                with patch.object(adapter, "invoke") as call:
                    dispatch(plan["systems"][name], "prompt", 5)
                self.assertEqual(keys.intersection(call.call_args.kwargs["env"]), {key})
            self.assertTrue(keys.issubset(os.environ))

    def test_config_normalization_and_provider_specific_fields(self):
        codex_cfg = dict(id="a", provider="codex", model="one")
        for invalid in (dict(LOCAL, id="second"), dict(codex_cfg, effort="unknown"),
                        dict(codex_cfg, provider="dsh", effort="medium"),
                        dict(codex_cfg, provider="claude-code", tools=["shell"]),
                        dict(codex_cfg, provider="antigravity", model="--some-flag"),
                        dict(codex_cfg, provider="api", effort="high")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                control.providers.parse([LOCAL, invalid])
        self.assertEqual(control.providers.parse([LOCAL, codex_cfg])["a"]["effort"], "medium")
        with self.assertRaises(ValueError):
            control.providers.parse([])

    def test_single_system_max_with_standard_trials(self):
        with patch.object(control.codex, "version", return_value="codex-cli test"):
            plan = self.freeze([dict(id="only", provider="codex", model="example", effort="max")])
        self.assertEqual(plan["systems"]["only"]["effort"], "max")
        self.assertEqual(plan["budget"]["trials"], 3)
        self.assertEqual(len(set(control.slots(plan, "trials"))), 36)
        self.assertEqual(control.load(self.batch, self.tech), plan)

    def test_matched_single_workloads_are_locked_and_isolated(self):
        from intuiarch.cli import cli
        from intuiarch.model import cli as model
        configs = self.root/"providers.json"
        configs.write_bytes(encode([LOCAL]))
        source = self.root/"source"
        commitment = control.freeze(source, self.tech, self.macros, providers_file=configs, single=True)
        (source/"trials").mkdir()
        (source/"grade-trials").mkdir()
        configs.write_bytes(encode([REMOTE]))
        args = cli().parse_args(["model","init","--batch",str(self.batch),"--tech",str(self.tech),
                                 "--sram",str(self.macros),"--providers",str(configs),
                                 "--single","--match-workloads",str(source)])
        changed = dict(control.code_lock(), **{"model/providers.py":"a"*64, "model/agy_quota.py":"b"*64})
        with patch.object(control, "code_lock", return_value=changed), patch.object(model.evaluate, "worker_lock"):
            lock = model.dispatch(args)
            plan = control.load(self.batch, self.tech)
        self.assertEqual(lock, {"plan":sha(plan)})
        self.assertEqual(plan["workload_source_sha256"], commitment)
        self.assertEqual(read(source/"seeds.json"), read(self.batch/"seeds.json"))
        self.assertNotEqual(read(source/"blind.json"), read(self.batch/"blind.json"))
        self.assertEqual(plan["models"], ["remote"])
        self.assertEqual(len(list(control.slots(plan, "trials"))), 12)
        for task in control.TASKS:
            self.assertEqual(control.public_packet(source, task), control.public_packet(self.batch, task))
        self.assertFalse((self.batch/"trials").exists())
        self.assertFalse((self.batch/"grade-trials").exists())

    def test_matched_workloads_reject_drift_before_creating_batch(self):
        configs = self.root/"providers.json"
        configs.write_bytes(encode([LOCAL]))
        source = self.root/"source"
        control.freeze(source, self.tech, self.macros, providers_file=configs, single=True)
        def reject(**changes):
            options = dict(providers_file=configs, match_workloads=source, single=True)
            with self.assertRaises(ValueError):
                control.freeze(self.batch, self.tech, self.macros, **(options | changes))
            self.assertFalse(self.batch.exists())
        reject(single=False)
        reject(alpha=2)
        with patch.object(control, "code_lock", return_value=control.code_lock() | {"model/judge.py":"f"*64}):
            reject()
        packet = source/"public/T05.json"
        old = packet.read_bytes()
        packet.write_bytes(b"{}")
        reject()
        packet.write_bytes(old)
        plan = read(source/"plan.json")
        seeds = read(source/"seeds.json")
        for invalid in (seeds | {"T01":{}}, seeds | {"T02":seeds["T01"]},
                        seeds | {"T01":dict(seeds["T01"], review=123)}):
            (source/"seeds.json").write_bytes(encode(invalid))
            reject()
            altered = dict(plan, seeds=sha(invalid))
            (source/"plan.json").write_bytes(encode(altered))
            reject()
            (source/"lock").write_bytes(sha(altered).encode())
            reject()
