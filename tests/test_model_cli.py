"""Exercise the Model CLI adapters with real subprocesses and no provider accounts."""
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.model import model_cli, providers


PROMPT = '设计一个模块\n// "估计PPA"\n--model ignored\n'
ANSWER = "// INTUIARCH_PREDICT {}\nmodule top; endmodule\n"
MODELS = {"claude-code": "claude-example", "antigravity": "gemini-example", "dsh": "deepseek-flash"}

# Only these three executables are on PATH during the test. Capture the request before
# replying so we can check the temporary profile and the stdin wire format after exit.
FAKE = """
import json, os, sys, time
from pathlib import Path

root = Path(__file__).parent
args = sys.argv[1:]
call = dict(program=Path(__file__).name, args=args, cwd=os.getcwd(),
            stdin=sys.stdin.buffer.read().decode(), pid=os.getpid(), group=os.getpgrp())
if '--patch' in args:
    call['patch'] = json.loads(Path(args[args.index('--patch')+1]).read_text())
    call['home'] = os.environ['DSH_HOME']
with (root/'calls').open('a') as f:
    print(json.dumps(call), file=f)
if args == ['--version']:
    versions = {'claude': '2.1.2 (Claude Code)', 'agy': 'agy v1.6.0', 'dsh': '0.3.0-rc.4'}
    print(os.getenv('FAKE_VERSION', versions[call['program']]),
          file=sys.stderr if call['program'] == 'agy' else sys.stdout)
else:
    print('private diagnostics', file=sys.stderr)
    sys.stdout.buffer.write((root/'response').read_bytes())
    sys.stdout.flush()
    time.sleep(float(os.getenv('FAKE_SLEEP', 0)))
sys.exit(int(os.getenv('FAKE_EXIT', 0)))
"""


def claude(**changes):
    result = dict(type="result", subtype="success", is_error=False, num_turns=1, result=ANSWER,
                  stop_reason="end_turn", usage=dict(input_tokens=10, output_tokens=9,
                  cache_read_input_tokens=4, cache_creation_input_tokens=2))
    return dict(result, **changes)


def agy(**changes):
    result = dict(status="SUCCESS", response=ANSWER, num_turns=1,
                  usage=dict(input_tokens=16, output_tokens=9, cache_read_tokens=4,
                             thinking_tokens=5, total_tokens=25))
    return dict(event="result", result=dict(result, **changes))


SESSION = dict(type="session", sessionId="one")
STEP = dict(type="status", phase="step_end", turn=1, step=1,
            usage=dict(inputTokens=10, outputTokens=9, cacheReadTokens=4,
                       cacheWriteTokens=2, reasoningTokens=5, totalTokens=25))
FINAL = dict(type="final", sessionId="one", text=ANSWER, reason=dict(kind="completed"))


class ModelCli(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for name in ("claude", "agy", "dsh"):
            exe = self.root/name
            exe.write_text(f"#!{sys.executable}\n" + FAKE)
            exe.chmod(0o700)
        self.enterContext(patch.dict(os.environ, clear=True, PATH=str(self.root),
                                    HOME=str(self.root), DEEPSEEK_API_KEY="local-test"))

    def calls(self):
        return [json.loads(row) for row in (self.root/"calls").read_text().splitlines()]

    def invoke(self, provider, events, status="OK", *, effort="high", seconds=5, code=0):
        raw = events if isinstance(events, bytes) else "".join(json.dumps(e)+"\n" for e in events).encode()
        (self.root/"response").write_bytes(raw)
        config = dict(provider=provider, model=MODELS[provider])
        if effort is not None:
            config["effort"] = effort
        with patch.dict(os.environ, FAKE_EXIT=str(code)):
            result = model_cli.invoke(config, PROMPT, seconds)
        self.assertEqual(result["status"], status)
        self.assertEqual(result["answer"], ANSWER if status == "OK" else "")
        self.assertEqual(result["tools"], ["tool_call"] if status == "TOOL_VIOLATION" else [])
        self.assertGreaterEqual(result["wall_ms"], 0)
        self.assertNotIn("private", str(result))
        if status in ("INFRA_ERROR", "TOOL_VIOLATION"):
            self.assertEqual(result["usage"], {})
        return result

    def test_version_probe_once_per_provider(self):
        configs = providers.parse([dict(id=k, provider=k, model=v) for k, v in MODELS.items()] +
                                  [dict(id="another", provider="dsh", model="deepseek-v4-pro")])
        systems = providers.systems(configs)
        self.assertEqual({k: s["version"] for k, s in systems.items()},
                         {"claude-code": "2.1.2", "antigravity": "1.6.0",
                          "dsh": "0.3.0-rc.4", "another": "0.3.0-rc.4"})
        self.assertCountEqual([c["program"] for c in self.calls()], ["claude", "agy", "dsh"])
        for call in self.calls():
            self.assertEqual(call["args"], ["--version"])
            self.assertEqual(call["stdin"], "")
            self.assertFalse(Path(call["cwd"]).exists())
        for env in (dict(FAKE_VERSION="unknown"), dict(FAKE_EXIT="2")):
            with patch.dict(os.environ, env), self.assertRaises(ValueError):
                model_cli.version("dsh")

    def test_claude(self):
        msg = dict(content=[dict(type="thinking", thinking="private"), dict(type="text", text="draft")])
        reply = self.invoke("claude-code", [dict(type="assistant", message=msg), claude()])
        self.assertEqual(reply["usage"], dict(input_tokens=16, output_tokens=9, cached_input_tokens=4,
                         cache_write_input_tokens=2, reasoning_output_tokens=0))
        call, = self.calls()
        self.assertEqual((call["program"], call["stdin"]), ("claude", PROMPT))
        self.assertEqual(call["args"], [
            "--print", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--safe-mode", "--disable-slash-commands", "--tools", "", "--strict-mcp-config",
            "--disallowedTools", "*", "--permission-mode", "dontAsk", "--max-turns", "1",
            "--model", MODELS["claude-code"], "--effort", "high"])

    def test_antigravity(self):
        for effort in (None, "max"):
            events = [dict(event="init", init=dict(tools=["run_command"])),
                      dict(event="step_update", step_update=dict(step_type="agent_response",
                                                               text_delta="private")), agy()]
            reply = self.invoke("antigravity", events, effort=effort)
            self.assertEqual(reply["usage"], dict(input_tokens=16, output_tokens=9, cached_input_tokens=4,
                             cache_write_input_tokens=0, reasoning_output_tokens=5))
            call = self.calls()[-1]
            self.assertEqual(call["program"], "agy")
            line, = call["stdin"].splitlines()
            self.assertEqual(json.loads(line), dict(event="user", message=dict(content=PROMPT)))
            args = call["args"]
            settings = args[args.index("--settings")+1]
            self.assertEqual(args, [
                "--no-server", "--input-format", "stream-json", "--output-format", "stream-json",
                "--disable-slash-commands", "--settings", settings, "--model", MODELS["antigravity"]
            ] + (["--effort", effort] if effort else []))
            opts = json.loads(settings)
            self.assertEqual((opts["agentMode"], opts["toolPermission"]), ("", "strict"))
            self.assertFalse(opts["allowNonWorkspaceAccess"])
            self.assertCountEqual(opts["permissions"]["deny"], [
                "read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)",
                "command(*)", "mcp(*)", "unsandboxed(*)"])

    def test_dsh_isolated_profile_and_metering(self):
        events = [SESSION, dict(type="thinking", text="private"), dict(type="text", text="draft"),
                  STEP, dict(STEP, step=2, usage=dict(inputTokens=2, outputTokens=1)), FINAL]
        for _ in range(2):
            reply = self.invoke("dsh", events, effort="low")
            self.assertEqual(reply["usage"], dict(input_tokens=18, output_tokens=10, cached_input_tokens=4,
                             cache_write_input_tokens=2, reasoning_output_tokens=5))
        first, second = self.calls()
        self.assertNotEqual(first["cwd"], second["cwd"])
        for call in (first, second):
            cwd = Path(call["cwd"])
            self.assertFalse(cwd.exists())
            self.assertEqual((call["program"], call["stdin"]), ("dsh", PROMPT))
            self.assertEqual(call["home"], str(cwd/"dsh"))
            self.assertEqual(call["args"], ["--profile", "headless", "--patch", str(cwd/"model.yml"),
                             "--permission-mode", "read-only", "--approval-policy", "never", "--json", "-"])
            rows = {row["id"]: row for row in call["patch"]}
            self.assertEqual(rows["agent-default-model"]["config"],
                             dict(provider="deepseek-official", model=MODELS["dsh"], reasoningEffort="low"))
            self.assertEqual(rows["tool-registry-native"]["config"]["allow"], [])
            self.assertTrue(rows["agent-instructions"]["disabled"])
            self.assertTrue(rows["llm-retry"]["disabled"])
            self.assertNotIn("local-test", str(call))

    def test_tool_calls_including_denials_override_final_answer(self):
        for event in (dict(type="assistant", message=dict(content=[dict(type="tool_use")])),
                      dict(type="assistant", message=dict(stop_reason="tool_use", content=[])),
                      dict(type="tool_progress"), dict(type="tool_result")):
            self.invoke("claude-code", [event, claude()], "TOOL_VIOLATION")
        self.invoke("claude-code", [claude(permission_denials=["private"])], "TOOL_VIOLATION", code=1)
        usage = dict(claude()["usage"], server_tool_use=dict(web_search_requests=1))
        self.invoke("claude-code", [claude(usage=usage)], "TOOL_VIOLATION")
        for step in (dict(step_type="tool"), dict(step_type="checkpoint", tool_name="private"),
                     dict(step_type="agent_response", tool_info=dict(name="private"))):
            event = dict(event="step_update", step_update=step)
            self.invoke("antigravity", [event, agy()], "TOOL_VIOLATION")
        for kind in ("tool_call", "tool_result"):
            self.invoke("dsh", [SESSION, dict(type=kind, tool="private"), STEP, FINAL], "TOOL_VIOLATION")

    def test_reject_multiple_or_invalid_turns(self):
        for n in (2, True, 1.0):
            self.invoke("claude-code", [claude(num_turns=n)], "INFRA_ERROR")
            self.invoke("antigravity", [agy(num_turns=n)], "INFRA_ERROR")
        self.invoke("dsh", [SESSION, STEP, dict(STEP, turn=2), FINAL], "INFRA_ERROR")
        other = dict(type="status", phase="turn_start", turn=2)
        self.invoke("dsh", [SESSION, STEP, other, FINAL], "INFRA_ERROR")
        self.invoke("dsh", [SESSION, dict(STEP, turn=True), FINAL], "INFRA_ERROR")
        for sid in ("", None):
            self.invoke("dsh", [dict(SESSION, sessionId=sid), STEP, dict(FINAL, sessionId=sid)], "INFRA_ERROR")
        for provider, events in (("claude-code", [claude()]), ("antigravity", [agy()]),
                                 ("dsh", [SESSION, STEP, FINAL])):
            self.invoke(provider, events + events[-1:], "INFRA_ERROR")
            self.invoke(provider, events[:-1], "INFRA_ERROR")
            self.invoke(provider, events, "INFRA_ERROR", code=2)

    def test_reject_incomplete_or_invalid_receipts(self):
        for row in (claude(is_error=True), claude(subtype="error"), claude(result=" "),
                    claude(usage={}), claude(usage=dict(input_tokens=True, output_tokens=1))):
            self.invoke("claude-code", [row], "INFRA_ERROR")
        for row in (agy(status="ERROR"), agy(status="WAITING"), agy(error="private"),
                    agy(usage=dict(input_tokens=1, output_tokens=3, cache_read_tokens=2)),
                    agy(usage=dict(input_tokens=1, output_tokens=3, thinking_tokens=4))):
            self.invoke("antigravity", [row], "INFRA_ERROR")
        unmetered = dict(type="status", phase="step_end", turn=1, step=2)
        for rows in ([FINAL], [STEP, unmetered, FINAL], [STEP, dict(FINAL, sessionId="other")],
                     [STEP, dict(type="error"), FINAL], [STEP, dict(FINAL, reason=dict(kind="failed"))],
                     [dict(STEP, usage=dict(inputTokens=-1, outputTokens=0)), FINAL]):
            self.invoke("dsh", [SESSION, *rows], "INFRA_ERROR")
        valid = b"\n".join(json.dumps(e).encode() for e in (SESSION, STEP, FINAL))
        for raw in (b"not-json", b"\xff", b'{"type":"a","type":"b"}', b"null"):
            self.invoke("dsh", raw+b"\n"+valid, "INFRA_ERROR")

    def test_truncation_preserves_metering_and_discards_the_partial_answer(self):
        message = dict(content=[dict(type="text", text="private")], stop_reason="max_tokens")
        for events in ([claude(stop_reason="max_tokens")], [dict(type="assistant", message=message), claude()]):
            result = self.invoke("claude-code", events, "BUDGET_EXCEEDED")
            self.assertEqual(result["usage"]["output_tokens"], 9)

    def test_deadline_kills_the_process_group_even_after_stdout_is_written(self):
        self.invoke("claude-code", [], "BUDGET_EXCEEDED", seconds=0)
        self.assertFalse((self.root/"calls").exists())
        with patch.dict(os.environ, FAKE_SLEEP="5"), patch.object(os, "killpg", wraps=os.killpg) as kill:
            result = self.invoke("dsh", [SESSION, STEP, FINAL], "BUDGET_EXCEEDED", seconds=.5)
        self.assertLess(result["wall_ms"], 3000)
        call, = self.calls()
        self.assertEqual(call["group"], call["pid"])
        kill.assert_called_once_with(call["group"], signal.SIGKILL)
        self.assertFalse(Path(call["cwd"]).exists())

    def test_output_limit_is_enforced_while_the_child_is_still_running(self):
        with patch.dict(os.environ, FAKE_SLEEP="5"), patch.object(model_cli, "_MAX_OUTPUT", 2048):
            result = self.invoke("dsh", b"x"*2049, "INFRA_ERROR", seconds=3)
        self.assertLess(result["wall_ms"], 2500)
        self.assertFalse(Path(self.calls()[0]["cwd"]).exists())
