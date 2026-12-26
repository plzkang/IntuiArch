"""Model-mode routing. Only public, validated settings enter the batch plan."""
from functools import partial
import os
import re

from .. import codex
from ..protocol import require
from . import model_api, model_cli


def parse(entries):
    """Map filesystem-safe experiment IDs to provider-owned model identifiers."""
    require(isinstance(entries, list) and entries, "need at least one model")
    result = {}
    for entry in entries:
        require(isinstance(entry, dict) and {"id", "provider", "model"} <= entry.keys(),
                "each system needs id, provider and model")
        name, provider = entry["id"], entry["provider"]
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name)
                and name not in result, "invalid or duplicate system id")
        config = {k: v for k, v in entry.items() if k != "id"}
        if provider == "api":
            require(config.keys() <= {"provider", "model", "base_url", "key_env",
                                      "max_tokens", "reasoning_effort"},
                    "unknown API setting; supply key_env, never a credential")
            config.setdefault("base_url", "https://api.openai.com/v1")
            config.setdefault("key_env", "OPENAI_API_KEY")
            model_api.validate(config)
            config["base_url"] = config["base_url"].rstrip("/")
        else:
            allowed = {"provider", "model", "effort"}
            if provider == "antigravity":
                allowed.add("quota_group")
            require(config.keys() <= allowed, "unknown CLI setting")
            require(isinstance(provider, str) and provider in ("codex", *model_cli.COMMANDS),
                    "unknown model provider")
            model = config["model"]
            pattern = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}" if provider == "codex" else (
                r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,255}")
            require(isinstance(model, str) and re.fullmatch(pattern, model), "invalid model ID")
            if "quota_group" in config:
                group = config["quota_group"]
                require(group in ("gemini", "3p") and
                        (model.startswith("gemini-") if group == "gemini" else
                         model.startswith(("claude-", "gpt-"))), "wrong Antigravity quota group")
            if provider == "dsh":
                levels = ("off", "low", "high", "max")
                config.setdefault("effort", "high")
            else:
                levels = codex.EFFORTS if provider == "codex" else ("low", "medium", "high", "xhigh", "max")
                # agy model slugs may encode effort already.
                if provider != "antigravity":
                    config.setdefault("effort", "medium")
            require("effort" not in config or config["effort"] in levels, "unsupported reasoning effort")
        require(config not in result.values(), "need distinct model systems")
        result[name] = config
    return result


def versions(configs):
    """Check only CLIs selected for this batch. API calls have no CLI dependency."""
    selected = {}
    for config in configs.values():
        kind = config["provider"]
        if kind not in selected:
            if kind == "api":
                selected[kind] = "chat-completions/v1"
            elif kind == "codex":
                selected[kind] = codex.version()
            else:
                selected[kind] = model_cli.version(kind)
    return selected


def systems(configs, pinned=None):
    versions_by_kind = versions(configs) if pinned is None else pinned
    locked = {}
    for name, config in configs.items():
        kind = config["provider"]
        version = versions_by_kind[kind]
        require(isinstance(version, str) and version, "missing provider version")
        if kind == "codex":
            system = codex.system(config["model"], config["effort"], version)
        else:
            system = dict(protocol="intuiarch.model-system/v1", version=version,
                          model=config["model"], tools=[])
        locked[name] = dict(system, provider=kind, config=config)
    return locked


def verify(names, locked, live):
    require(set(names) == set(locked), "system inventory mismatch")
    configs = parse([dict(id=name, **locked[name]["config"]) for name in names])
    pinned = None if live else {s["provider"]: s["version"] for s in locked.values()}
    require(systems(configs, pinned) == locked, "tool version mismatch")


def check_environment(locked):
    """Catch missing keys before creating any non-repeatable model requests."""
    for system in locked.values():
        config = system["config"]
        key = config.get("key_env")
        if config["provider"] == "dsh":
            key = "DEEPSEEK_API_KEY"
        if key:
            require(os.environ.get(key), f"missing provider environment variable: {key}")
            require(re.fullmatch(r"[!-~]+", os.environ[key]), f"invalid credential in {key}")


def dispatcher(locked):
    """Keep credentials selected for another endpoint out of model CLI environments."""
    if not any(s["provider"] != "codex" for s in locked.values()):
        return codex.invoke
    keys = {"DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
            "GEMINI_API_KEY", "GOOGLE_API_KEY"}
    keys.update(s["config"]["key_env"] for s in locked.values() if s["config"].get("key_env"))
    return partial(invoke, keys=keys)


def invoke(system, message, seconds, *, keys):
    kind = system["provider"]
    if kind == "api":
        return model_api.invoke(system["config"], message, seconds)
    own = {"codex": {"OPENAI_API_KEY"}, "claude-code": {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"},
           "antigravity": {"GEMINI_API_KEY", "GOOGLE_API_KEY"}, "dsh": {"DEEPSEEK_API_KEY"}}
    excluded = keys - own[kind]
    env = {name: value for name, value in os.environ.items() if name not in excluded}
    if kind == "codex":
        return codex.invoke(system, message, seconds, env=env)
    return model_cli.invoke(system["config"], message, seconds, env=env)
