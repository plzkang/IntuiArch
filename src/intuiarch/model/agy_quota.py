"""Admission for one serial Antigravity queue. Never persist CLI diagnostics."""
from datetime import datetime, timezone
import re
import subprocess
import sys
import tempfile
import time

from ..protocol import decode, require


def buckets(raw, group):
    data = decode(raw)
    require(data["status"] == "SUCCESS" and data["command"]["name"] == "usage",
            "unavailable Antigravity usage")
    entries = [b for g in data["command"]["data"]["groups"] for b in g["buckets"]]
    result = {}
    for window in ("5h", "weekly"):
        row, = (b for b in entries if b["id"] == f"{group}-{window}")
        value = row["remaining_fraction"]
        require(row["window"] == window and type(value) in (int, float) and 0 <= value <= 1,
                "invalid quota window")
        reset = row.get("reset_time")
        if reset:
            reset = datetime.fromisoformat(reset)
            require(reset.tzinfo is not None, "ambiguous quota reset")
            reset = reset.astimezone(timezone.utc)
        result[window] = (value, reset)
    return result


def _read(group):
    with tempfile.TemporaryDirectory(prefix="intuiarch-usage-") as cwd:
        usage = subprocess.run(["agy", "usage", "--json"], cwd=cwd, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    require(usage.returncode == 0, "usage query failed")
    return buckets(usage.stdout, group)


def wait(group, *, refused=False):
    require(group in ("gemini", "3p"), "unknown quota group")
    if refused:
        print(f"{group} pre-generation quota refusal, rechecking", file=sys.stderr, flush=True)
        time.sleep(120)
    while True:
        try:
            state = _read(group)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError,
                OSError, subprocess.TimeoutExpired):
            print(f"{group} usage unavailable, waiting", file=sys.stderr, flush=True)
            time.sleep(120)
            continue
        now = datetime.now(timezone.utc)
        depleted = [reset for value, reset in state.values() if value == 0]
        summary = " ".join(f"{name}={value:.3%}" for name, (value, _) in state.items())
        resets = [d for d in depleted if d and d > now]
        retry = max(resets) if resets else None
        status = "ready" if not depleted else ("waiting until " + retry.isoformat() if retry else "waiting")
        print(now.isoformat(timespec="seconds"), group, summary, status, file=sys.stderr, flush=True)
        if not depleted:
            return
        time.sleep(min(3600, (retry-now).total_seconds()+2) if retry else 120)


_QUOTA = re.compile(r"quota.{0,60}(?:exceed|exhaust|deplet|reached|limit)|"
                    r"(?:exceed|exhaust|deplet|reached).{0,60}quota|"
                    r"resource_exhausted|rate[_ -]?limit(?:ed|[_ -]?exceeded| reached)", re.I)


def rejected(raw, code, stderr):
    """Only a provider refusal with no generation is safe to dispatch again."""
    if not raw.strip():
        return code > 0 and bool(_QUOTA.search(stderr.decode(errors="replace")))
    try:
        events = [decode(line) for line in raw.splitlines() if line.strip()]
        if any(e["event"] not in ("init", "result") for e in events):
            return False
        r, = (e["result"] for e in events if e["event"] == "result")
        if r.get("status") not in ("ERROR", "FAILED", "FAILURE") or r.get("response"):
            return False
        usage = r.get("usage") or {}
        if any(usage.get(k) for k in ("output_tokens", "thinking_tokens", "tool_calls")):
            return False
        return bool(_QUOTA.search(str(r.get("error", ""))))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False
