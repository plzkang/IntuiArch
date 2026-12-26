"""Shared validation, serialization and file checks for RTL evaluations."""
from hashlib import sha256
import json
import math
import re


class ProtocolError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ProtocolError(message)


def unique(pairs):
    out = {}
    for k, v in pairs:
        require(k not in out, f"duplicate JSON member {k!r}")
        out[k] = v
    return out


def decode(raw):
    def invalid(value):
        raise ProtocolError(f"invalid number {value}")

    def number(value):
        result = float(value)
        require(math.isfinite(result), "non-finite number")
        return result

    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid, parse_float=number)
    except (RecursionError, ValueError) as err:
        raise ProtocolError(f"invalid JSON: {err}") from err


def jsonline(value):
    return (json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True) + "\n").encode()


def encode(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()


def digest(data):
    return sha256(data).hexdigest()


def hashes(files):
    return {n: digest(b) for n, b in sorted(files.items())}


def safe_file(root, name, limit):
    path = root / name
    require(not path.is_symlink() and path.is_file(), f"need a regular file: {name}")
    require(0 < path.stat().st_size <= limit, f"size outside limit: {name}")
    return path.read_bytes()


def check_rtl(raw):
    """Check the self-contained RTL subset."""
    text = raw.decode("utf8")
    require("\0" not in text, "NUL in source")
    text = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.S)
    # Only self-contained sources. Do not let preprocessing inject other files
    # or allow simulation callbacks to control a judge.
    ticks = re.findall(r"\x60\s*(\w+)", text)
    require(set(ticks) <= {"timescale", "default_nettype"}, "unsupported preprocessor directive")
    calls = set(re.findall(r"\$[A-Za-z_]\w*", text))
    allowed = {"$clog2", "$unsigned", "$signed", "$bits", "$size", "$high", "$low",
               "$left", "$right", "$isunknown", "$onehot", "$onehot0", "$countones"}
    require(calls <= allowed, f"unsupported system tasks {sorted(calls - allowed)}")
    require(not re.search(r"\b(?:force|release|bind|defparam|program|checker)\b|DPI-C|\$root\b", text),
            "external references or verification-only constructs are not RTL")
    require(not re.search(r"\btb\b\s*\.|\bmodule\s+tb\b", text),
            "the driver is not part of the DUT")
