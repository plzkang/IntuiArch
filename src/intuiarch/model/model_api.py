"""One stateless OpenAI-compatible Chat Completions call per Model request."""
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from ..protocol import decode, jsonline, require


# Cap the entire envelope, including provider metadata and any reasoning.
_RESPONSE_BYTES = 4 * 1024 * 1024


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate(config):
    """Validate public settings without looking up keys or contacting the endpoint."""
    require(isinstance(config, dict) and {"model", "base_url", "key_env"} <= config.keys(),
            "API requires model, base_url and key_env")
    model = config["model"]
    require(isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:+/-]{0,255}", model),
            "invalid API model ID")
    url = config["base_url"]
    require(isinstance(url, str) and re.fullmatch(r"[!-~]{1,2048}", url)
            and not any(c in url for c in "@?#%\\"),
            "API base_url must not contain credentials, query or fragment")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("invalid API base_url") from None
    require(host and parts.scheme in ("http", "https") and port != 0
            and parts.netloc.lower() == (f"[{host}]" if ":" in host else host)
            + (f":{port}" if port else ""), "invalid API origin")
    require(not parts.path.rstrip("/").endswith("/chat/completions")
            and all(p not in (".", "..") for p in parts.path.split("/")),
            "API base_url must be a prefix without /chat/completions")
    key_env = config["key_env"]
    require(key_env is None or isinstance(key_env, str)
            and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key_env), "invalid API key_env name")
    require(_loopback(host) or (parts.scheme == "https" and key_env is not None),
            "remote API requires HTTPS and key_env")
    if "max_tokens" in config:
        require(type(config["max_tokens"]) is int and config["max_tokens"] > 0,
                "API max_tokens must be a positive integer")
    if "reasoning_effort" in config:
        require(config["reasoning_effort"] in ("none", "minimal", "low", "medium", "high", "xhigh"),
                "invalid API reasoning_effort")


def _usage(row):
    prompt = row.get("prompt_tokens_details")
    completion = row.get("completion_tokens_details")
    # Some compatible servers return null for optional detail objects. DeepSeek
    # reports cache hits alongside prompt_tokens rather than in its breakdown.
    cached = row.get("prompt_cache_hit_tokens", 0)
    if prompt is not None:
        cached = prompt.get("cached_tokens", cached)
    counts = dict(input_tokens=row["prompt_tokens"], output_tokens=row["completion_tokens"],
                  cached_input_tokens=cached,
                  reasoning_output_tokens=completion.get("reasoning_tokens", 0) if completion is not None else 0,
                  cache_write_input_tokens=0)
    require(all(type(n) is int and n >= 0 for n in counts.values())
            and counts["cached_input_tokens"] <= counts["input_tokens"]
            and counts["reasoning_output_tokens"] <= counts["output_tokens"],
            "invalid API usage")
    if "total_tokens" in row:
        require(type(row["total_tokens"]) is int and row["total_tokens"] ==
                counts["input_tokens"] + counts["output_tokens"], "inconsistent API usage")
    return counts


def _parse(data, key):
    require(data.get("error") is None and len(data["choices"]) == 1, "expected one API choice")
    choice = data["choices"][0]
    message, reason = choice["message"], choice["finish_reason"]
    usage = _usage(data["usage"])
    if reason in ("tool_calls", "function_call") or message.get("tool_calls") or message.get("function_call"):
        return dict(status="TOOL_VIOLATION", usage=usage, answer="", tools=["api_tool_call"])
    if reason == "length":
        return dict(status="BUDGET_EXCEEDED", usage=usage, answer="", tools=[])
    text = message["content"]
    require(reason == "stop" and message["role"] == "assistant"
            and not message.get("refusal") and not message.get("audio")
            and isinstance(text, str) and text.strip() and not (key and key in text)
            and not text.lstrip().startswith("<think>"), "expected a final text answer")
    text.encode("utf-8")  # Reject unpaired surrogates before the design reaches nomination.
    return dict(status="OK", usage=usage, answer=text, tools=[])


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _request(config, message):
    key = None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if config["key_env"] is not None:
        key = os.environ[config["key_env"]]
        require(re.fullmatch(r"[!-~]+", key), "missing or invalid API key")
        headers["Authorization"] = "Bearer " + key
    body = dict(model=config["model"], messages=[dict(role="user", content=message)], stream=False)
    for name in ("max_tokens", "reasoning_effort"):
        if name in config:
            body[name] = config[name]
    url = config["base_url"].rstrip("/") + "/chat/completions"
    proxy = ProxyHandler({}) if _loopback(urlsplit(url).hostname) else ProxyHandler()
    with build_opener(proxy, _NoRedirect()).open(Request(url, jsonline(body), headers)) as response:
        require(response.status == 200, "unexpected API status")
        raw = response.read(_RESPONSE_BYTES + 1)
        require(len(raw) <= _RESPONSE_BYTES, "API response too large")
    return _parse(decode(raw), key)


def invoke(config, message, seconds):
    """Bound DNS, TLS and the entire response, including slow streaming, by one deadline."""
    start = time.monotonic()
    result = dict(status="INFRA_ERROR", usage={}, answer="", tools=[])
    if seconds <= 0:
        return dict(result, status="BUDGET_EXCEEDED", wall_ms=0)
    try:
        validate(config)
        # The key is read only in the worker. Discard stderr from all error paths.
        worker = [sys.executable, "-P", "-B", "-m", "intuiarch.model.model_api"]
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
        proc = subprocess.run(worker, env=env, input=jsonline([config, message]),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=seconds)
        if proc.returncode == 0:
            result = decode(proc.stdout)
    except subprocess.TimeoutExpired:
        result["status"] = "BUDGET_EXCEEDED"
    except (OSError, ValueError):
        pass
    return dict(result, wall_ms=round(1000 * (time.monotonic() - start)))


if __name__ == "__main__":
    settings, prompt = decode(sys.stdin.buffer.read())
    validate(settings)
    sys.stdout.buffer.write(jsonline(_request(settings, prompt)))
