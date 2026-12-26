"""One fresh, tool-restricted headless CLI turn for Model mode."""
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import tempfile
import time

from ..protocol import decode, jsonline, require

COMMANDS = {"claude-code": "claude", "antigravity": "agy", "dsh": "dsh"}


def version(provider):
    name = COMMANDS[provider]
    with tempfile.TemporaryDirectory(prefix="intuiarch-version-") as cwd:
        probe = subprocess.run([name, "--version"], cwd=cwd, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=30)
    text = (probe.stdout or probe.stderr).decode(errors="replace")
    match = re.search(r"\b[vV]?(\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?)\b", text)
    require(probe.returncode == 0 and match, f"cannot identify {name} version")
    return match[1]


def _command(config, message, cwd, env):
    kind, model = config["provider"], config["model"]
    name = COMMANDS[kind]
    body = message.encode()
    if kind == "claude-code":
        argv = [name, "--print", "--output-format", "stream-json", "--verbose",
                "--no-session-persistence", "--safe-mode", "--disable-slash-commands",
                "--tools", "", "--strict-mcp-config", "--disallowedTools", "*",
                "--permission-mode", "dontAsk", "--max-turns", "1",
                "--model", model, "--effort", config["effort"]]
    elif kind == "antigravity":
        deny = ["read_file(*)", "write_file(*)", "read_url(*)", "execute_url(*)",
                "command(*)", "mcp(*)", "unsandboxed(*)"]
        settings = dict(agentMode="", toolPermission="strict", permissions=dict(deny=deny),
                        allowNonWorkspaceAccess=False)
        argv = [name, "--no-server", "--input-format", "stream-json",
                "--output-format", "stream-json", "--disable-slash-commands",
                "--settings", json.dumps(settings), "--model", model]
        if "effort" in config:
            argv.extend(["--effort", config["effort"]])
        body = jsonline(dict(event="user", message=dict(content=message)))
    else:
        # DSH selects the model through a Cordis profile patch, not a --model flag.
        patch = [
            dict(id="agent-default-model", config=dict(provider="deepseek-official",
                 model=model, reasoningEffort=config["effort"])),
            dict(id="tool-registry-native", config=dict(allow=[])),
            dict(id="agent-instructions", disabled=True),
            dict(id="llm-retry", disabled=True),
        ]
        env["DSH_HOME"] = str(cwd/"dsh")
        path = cwd/"model.yml"
        path.write_bytes(jsonline(patch))  # JSON arrays are valid YAML.
        argv = [name, "--profile", "headless", "--patch", str(path), "--permission-mode",
                "read-only", "--approval-policy", "never", "--json", "-"]
    return argv, body, env


def _counts(inputs, outputs, cached=0, created=0, reasoning=0, *, cache_included=False):
    require(all(type(n) is int and n >= 0 for n in (inputs, outputs, cached, created, reasoning)),
            "invalid CLI token counts")
    if not cache_included:
        inputs += cached + created
    require(inputs >= cached + created and outputs >= reasoning, "inconsistent CLI token counts")
    return dict(input_tokens=inputs, output_tokens=outputs, cached_input_tokens=cached,
                cache_write_input_tokens=created, reasoning_output_tokens=reasoning)


def _answer(text, usage):
    require(isinstance(text, str) and text.strip(), "missing final answer")
    text.encode("utf-8")
    return dict(status="OK", answer=text, usage=usage, tools=[])


def _failure(status):
    return dict(status=status, usage={}, answer="", tools=["tool_call"] if status == "TOOL_VIOLATION" else [])


def _claude(events):
    # Ignore text/analysis in intermediate blocks. Only result.result is a nomination.
    truncated = False
    for event in events:
        if event["type"] == "assistant":
            msg = event["message"]
            truncated |= msg.get("stop_reason") == "max_tokens"
            if msg.get("stop_reason") == "tool_use" or any(
                    "tool" in block["type"] for block in msg["content"]):
                return _failure("TOOL_VIOLATION")
        if event["type"] in ("tool_use", "tool_result", "tool_progress") or event.get("permission_denials"):
            return _failure("TOOL_VIOLATION")
    result, = [e for e in events if e["type"] == "result"]
    u = result["usage"]
    if any(u.get("server_tool_use", {}).values()):
        return _failure("TOOL_VIOLATION")
    require(result["subtype"] == "success" and result["is_error"] is False
            and type(result["num_turns"]) is int and result["num_turns"] == 1,
            "unsuccessful Claude Code turn")
    usage = _counts(u["input_tokens"], u["output_tokens"], u.get("cache_read_input_tokens", 0),
                    u.get("cache_creation_input_tokens", 0))
    if truncated or result.get("stop_reason") == "max_tokens":
        return dict(_failure("BUDGET_EXCEEDED"), usage=usage)
    return _answer(result["result"], usage)


def _antigravity(events, *, model=""):
    for event in events:
        if event["event"] == "step_update":
            step = event["step_update"]
            if step["step_type"] == "tool" or step.get("tool_info") or step.get("tool_name"):
                return _failure("TOOL_VIOLATION")
        elif event["event"] in ("tool_call", "tool_result"):
            return _failure("TOOL_VIOLATION")
    result, = [e["result"] for e in events if e["event"] == "result"]
    require(result["status"] == "SUCCESS" and not result.get("error")
            and type(result["num_turns"]) is int and result["num_turns"] == 1, "unsuccessful Antigravity turn")
    u = result["usage"]
    return _answer(result["response"], _counts(u["input_tokens"], u["output_tokens"],
                   u.get("cache_read_tokens", 0), reasoning=u.get("thinking_tokens", 0),
                   # Antigravity forwards Claude cache reads separately from
                   # uncached input, even when cache reads exceed the input.
                   cache_included=not model.startswith("claude-")))


def _dsh(events):
    if any(e["type"] in ("tool_call", "tool_result") for e in events):
        return _failure("TOOL_VIOLATION")
    session, = [e for e in events if e["type"] == "session"]
    final, = [e for e in events if e["type"] == "final"]
    require(isinstance(session["sessionId"], str) and session["sessionId"].strip()
            and final["sessionId"] == session["sessionId"] and final["reason"]["kind"] == "completed"
            and not any(e["type"] == "error" for e in events), "unsuccessful dsh turn")
    statuses = [e for e in events if e["type"] == "status"]
    steps = [e for e in statuses if e["phase"] == "step_end"]
    require(steps and all(type(e["turn"]) is int and e["turn"] >= 0 for e in statuses)
            and len({e["turn"] for e in statuses}) == 1, "expected one metered dsh turn")
    total = {}
    for step in steps:
        u = step["usage"]
        counts = _counts(u["inputTokens"], u["outputTokens"], u.get("cacheReadTokens", 0),
                         u.get("cacheWriteTokens", 0), u.get("reasoningTokens", 0))
        for key, value in counts.items():
            total[key] = total.get(key, 0) + value
    return _answer(final["text"], total)


def parse(provider, raw, *, model=""):
    events = [decode(line) for line in raw.splitlines() if line.strip()]
    if provider == "antigravity":
        return _antigravity(events, model=model)
    return {"claude-code": _claude, "dsh": _dsh}[provider](events)


_MAX_OUTPUT = 16 * 1024**2


def _run(argv, body, cwd, env, deadline, *, errors=subprocess.DEVNULL):
    # Read while the process runs. communicate() could first buffer an unbounded
    # stream of reasoning and progress events. A private anonymous input file
    # avoids blocking on a full stdin pipe when the CLI emits early diagnostics.
    with tempfile.TemporaryFile(dir=cwd) as prompt, selectors.DefaultSelector() as selector:
        prompt.write(body)
        prompt.seek(0)
        with subprocess.Popen(argv, cwd=cwd, env=env, stdin=prompt, stdout=subprocess.PIPE,
                              stderr=errors, start_new_session=True) as proc:
            try:
                selector.register(proc.stdout, selectors.EVENT_READ)
                buf = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise subprocess.TimeoutExpired(argv, 0)
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    require(len(buf) + len(chunk) <= _MAX_OUTPUT, "oversized CLI output")
                    buf.extend(chunk)
                return bytes(buf), proc.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass


def invoke(config, message, seconds, *, env=None):
    """Do not archive provider transcripts, stderr, tool arguments or private reasoning."""
    start = time.monotonic()
    if seconds <= 0:
        return dict(_failure("BUDGET_EXCEEDED"), wall_ms=0)
    try:
        with tempfile.TemporaryDirectory(prefix="intuiarch-model-") as tmp:
            argv, body, env = _command(config, message, Path(tmp), dict(os.environ if env is None else env))
            if config.get("quota_group"):
                from . import agy_quota
                while True:
                    with tempfile.TemporaryFile(dir=tmp) as errors:
                        raw, code = _run(argv, body, tmp, env, start + seconds, errors=errors)
                        errors.seek(0)
                        if not agy_quota.rejected(raw, code, errors.read(65536)):
                            break
                    # Only a confirmed refusal before generation is resumable.
                    agy_quota.wait(config["quota_group"], refused=True)
                    start = time.monotonic()
            else:
                raw, code = _run(argv, body, tmp, env, start + seconds)
            result = parse(config["provider"], raw, model=config["model"])
            require(code == 0 or result["status"] == "TOOL_VIOLATION", "CLI failed")
    except subprocess.TimeoutExpired:
        result = _failure("BUDGET_EXCEEDED")
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        result = _failure("INFRA_ERROR")
    return dict(result, wall_ms=round((time.monotonic() - start)*1000))
