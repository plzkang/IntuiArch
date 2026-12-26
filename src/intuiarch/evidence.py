"""Checkpoint order, deterministic evidence hashes and durable model call receipts."""
from . import codex
from .batch import persist
from .protocol import decode, digest, encode, require, safe_file

CHECKPOINTS = ["C0", "C1", "C2", "C3", "C4"]


def sha(value):
    return digest(encode(value))


def read(path):
    return decode(safe_file(path.parent, path.name, 16 * 1024**2))


def receipt(directory, system, prompt, seconds, offline, *, invoke=None):
    """A durable start before dispatch prevents resampling an uncertain call on resume."""
    request = dict(system=sha(system), prompt=digest(prompt.encode()), seconds=seconds)
    start, saved = directory / "request.json", directory / "receipt.json"
    started = start.exists()
    persist(start, encode(request), offline)
    if not saved.exists() and not offline:
        if seconds == 0:
            reply = dict(status="BUDGET_EXCEEDED", answer="", wall_ms=0, usage={}, tools=[])
        elif started:
            reply = dict(status="INFRA_ERROR", answer="", wall_ms=0, usage={}, tools=[],
                         detail="interrupted call, outcome unknown")
        else:
            reply = (invoke or codex.invoke)(system, prompt, seconds)
        persist(saved, encode(reply))
    reply = read(saved)
    require(reply["status"] in ("OK", "INFRA_ERROR", "TOOL_VIOLATION", "BUDGET_EXCEEDED")
            and type(reply["wall_ms"]) is int and reply["wall_ms"] >= 0, "bad call receipt")
    require(isinstance(reply["answer"], str) and isinstance(reply["usage"], dict)
            and reply["usage"].keys() <= set(codex.USAGE)
            and all(type(n) is int and n >= 0 for n in reply["usage"].values()), "bad call usage")
    if reply["status"] == "OK":
        require(not reply["tools"] and {"input_tokens", "output_tokens"} <= reply["usage"].keys(),
                "unexpected solver tools or missing usage")
    return reply, sha(request)
