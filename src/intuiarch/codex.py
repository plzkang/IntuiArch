"""Single-turn Codex CLI adapter. No solver-selected commands or working tree."""
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from .protocol import decode, digest, require

FLAGS = (
    "exec", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
    "--no-read-memories", "--no-subagents", "--web-search", "disabled",
    "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "unified_exec",
    "--disable", "apps", "--disable", "hooks", "--disable", "multi_agent",
    "--disable", "multi_agent_v2", "--json",
)
USAGE = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens",
         "cache_write_input_tokens")
MAX_BYTES = 128 * 1024
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def system(model, effort, version):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", model), "invalid model ID")
    require(effort in EFFORTS, "unsupported reasoning effort")
    require(isinstance(version, str) and version.startswith("codex-cli "), "need Codex CLI")
    return dict(protocol="intuiarch.system/v2", model=model, effort=effort, version=version,
                harness=digest(Path(__file__).read_bytes()), tools=list(FLAGS))


def version():
    return subprocess.check_output(["codex", "--version"], timeout=30, text=True).strip()


def prompt(packet, step, history, source, feedback):
    parts = [
        "You are the hardware designer in IntuiArch Model. Window C%d of C0-C4." % step,
        "Do not use tools, files, agents, or web. Reason from this message alone.",
        "Start with the required // INTUIARCH_PREDICT line. Then return complete synthesizable "
        "SystemVerilog for design.sv. No prose or fences.",
        "Connect at least two modules. Use Icarus -g2012 and Yosys read_verilog -sv compatible RTL.",
        "No includes, macros, black boxes, hierarchical TB references, attributes, DPI, initial",
        "blocks, system tasks or strings. Pure calculations like $clog2, $signed are allowed.",
        "Limit 128 KiB. Satisfy correctness and mechanisms first, then maximize the PPA objective.",
        packet["spec"],
    ]
    if step:
        parts += [
            "Keep improving your own design. You may also reply after the prediction with KEEP to carry it,",
            "or REVERT Cn to nominate a prior checkpoint by number. Only the final nomination counts.",
            "For small edits instead of a full replacement you may send one or more exact, unique",
            "line replacements in this format (markers on their own lines):",
            "<<<<<<< SEARCH\nold lines\n=======\nnew lines\n>>>>>>> REPLACE",
            "Prior checkpoint digests: " + ", ".join("C%d=%s" % (n, str(x["submission"])[:12])
                                                    for n, x in enumerate(history)),
            "Current design.sv:", source or "(no submission)", "Public feedback only:", feedback,
        ]
    return "\n".join(parts) + "\n"


def nominate(answer, source, history):
    """Return the last nomination. Never use simulation to choose a candidate."""
    text = answer.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3].strip()
    if not text or text == "KEEP":
        return None, None
    rollback = re.fullmatch(r"REVERT C([0-3])", text)
    if rollback:
        index = int(rollback[1])
        if index < len(history) and history[index]["submission"]:
            return None, index
        return None, None
    if text.startswith("<<<<<<< SEARCH"):
        sections = text.split("<<<<<<< SEARCH\n")
        if sections[0] or not source:
            return None, None
        text = source
        for block in sections[1:]:
            old, sep, rest = block.partition("\n=======\n")
            new, end, extra = rest.partition(">>>>>>> REPLACE")
            if not sep or not end or extra.strip() or not old or text.count(old) != 1:
                return None, None
            text = text.replace(old, new.removesuffix("\n"))
    text = text.strip() + "\n"
    if not text.strip() or len(text.encode()) > MAX_BYTES:
        return None, None
    return text, None


def parse(raw):
    answer, usage, tools = "", None, []
    for line in raw.splitlines():
        if not line.strip():
            continue
        event = decode(line)
        kind = event["type"]
        if kind == "turn.completed":
            require(usage is None, "multiple turns in solver output")
            usage = event["usage"]
        if kind in ("item.started", "item.completed"):
            item = event["item"]
            if item["type"] == "agent_message":
                if kind == "item.completed" and item.get("phase") in (None, "final_answer"):
                    answer = item["text"]
            elif item["type"] != "reasoning":
                tools.append(item["type"])
    require(isinstance(usage, dict) and {"input_tokens", "output_tokens"} <= usage.keys(),
            "Codex did not provide token usage")
    counts = {name: usage.get(name, 0) for name in USAGE}
    require(all(type(n) is int and n >= 0 for n in counts.values()), "invalid token accounting")
    return dict(answer=answer, usage=counts, tools=tools, status="TOOL_VIOLATION" if tools else "OK")


def invoke(config, message, seconds, *, env=None):
    argv = ["codex", *FLAGS, "--effort", config["effort"], "-m", config["model"], "-"]
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="intuiarch-solver-") as cwd:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        try:
            raw, _ = proc.communicate(message.encode(), timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            result = dict(status="BUDGET_EXCEEDED", usage={}, tools=[], answer="")
        else:
            # Never archive CLI stderr, auth material or private reasoning.
            try:
                require(proc.returncode == 0, f"Codex exit {proc.returncode}")
                result = parse(raw)
            except (ValueError, KeyError, TypeError):
                result = dict(status="INFRA_ERROR", usage={}, tools=[], answer="",
                              exit_code=proc.returncode)
    return dict(result, wall_ms=round(1000 * (time.monotonic() - start)))
