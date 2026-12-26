"""Self-estimates shared with the next window of one trial and kept out of scoring."""
import json
import math
import re
from statistics import median
from sys import float_info

from ..protocol import decode
from ..scoring import GATES


_FIELDS = ("throughput", "power_w", "latency_ns")
_PREFIX = re.compile(r"//[ \t]*INTUIARCH_PREDICT\b(.*)")
_FRAGMENT = re.compile(r'(?://\s*)?(?:[{}\[\],]|"[^"]*"\s*:)')


def instructions(families):
    names = json.dumps(list(families), separators=(",", ":"))
    return (
        "Before your design, KEEP, REVERT or SEARCH reply, put this single line first.\n"
        "// INTUIARCH_PREDICT {json}\n"
        "Replace {json} with one JSON object predicting the resulting design. "
        "Use exactly area_um2 (routed cell and macro area), fmax_mhz (estimated maximum "
        "clock) and families. The families object must have exactly these keys " + names + ". "
        "Each family object must contain exactly throughput (work/s), power_w (total watts) "
        "and latency_ns (whole measured case duration in ns), all at 50 MHz. "
        "Use positive finite JSON numbers for all estimates. No explanation. "
        "Your final prediction in each window is shown to you in the next window "
        "of this trial. Predictions are also analyzed later and do not affect scoring.\n"
    )


def estimate_field(sealed):
    """Render only the validated numeric payload from the preceding checkpoint."""
    prediction = sealed["prediction"]
    estimate = None
    if sealed["submission"] and prediction["status"] == "VALID":
        estimate = {key: prediction[key] for key in ("area_um2", "fmax_mhz", "families")}
    field = json.dumps({"估计PPA": estimate}, ensure_ascii=False, allow_nan=False,
                       sort_keys=True, separators=(",", ":"))
    return (
        f"Your own PPA estimate for the design sealed at {sealed['checkpoint']}. "
        "No backend measurements are provided. This estimate stays fixed throughout this "
        "window even if you edit the design. null means no valid prediction.\n"
        + field + "\n"
    )


def _positive(value):
    return type(value) in (int, float) and 0 < value <= float_info.max


def _valid(data, families):
    return (isinstance(data, dict) and set(data) == {"area_um2", "fmax_mhz", "families"}
            and _positive(data["area_um2"]) and _positive(data["fmax_mhz"])
            and isinstance(data["families"], dict) and bool(data["families"])
            and all(isinstance(key, str) and key for key in data["families"])
            and set(data["families"]) == set(families)
            and all(isinstance(row, dict) and set(row) == set(_FIELDS)
                    and all(map(_positive, row.values())) for row in data["families"].values()))


def split(answer, families):
    """Detach only outer prediction lines. Preserve embedded RTL comments and exact patches."""
    lines = answer.splitlines(keepends=True)
    active = [i for i, line in enumerate(lines) if line.strip()]
    if len(active) >= 2 and lines[active[0]].lstrip().startswith("```") and lines[active[-1]].strip() == "```":
        active = active[1:-1]
    start, end = 0, len(active)
    payloads = []
    malformed = False
    while start < end:
        line = lines[active[start]].strip()
        header = _PREFIX.fullmatch(line)
        if not header:
            if not re.match(r"INTUIARCH_PREDICT\s*[{\[]", line):
                break
            malformed = True
        payload = header[1].strip() if header else line.removeprefix("INTUIARCH_PREDICT").strip()
        payloads.append(payload)
        lines[active[start]] = ""
        start += 1
        # Recover a mistakenly wrapped JSON object without eating the command,
        # module declaration, or SEARCH body that follows the header.
        if not payload or (payload.startswith("{") and not payload.endswith("}")):
            while start < end and _FRAGMENT.match(lines[active[start]].strip()):
                lines[active[start]] = ""
                start += 1
                malformed = True
    while start < end and _PREFIX.fullmatch(lines[active[end-1]].strip()):
        end -= 1
        lines[active[end]] = ""
        malformed = True
    if not payloads and not malformed:
        return answer, dict(status="MISSING", detail="prediction line absent")
    clean = "".join(lines)
    if malformed or len(payloads) != 1:
        return clean, dict(status="INVALID", detail="expected one leading prediction line")
    try:
        data = decode(payloads[0])
    except ValueError:
        return clean, dict(status="INVALID", detail="invalid prediction JSON")
    if not _valid(data, families):
        return clean, dict(status="INVALID", detail="invalid fields, families or estimates")
    return clean, dict(status="VALID", **data)


def _physical(row, families):
    """Aggregate one route in the units of the prompt, retaining paired measurements."""
    if not isinstance(row, dict) or row.get("status") != "PASS":
        raise ValueError("physical run did not pass")
    gates = row.get("gates")
    if not isinstance(gates, dict) or set(gates) != set(GATES):
        raise ValueError("incomplete gates")
    failed = [name for name in GATES if gates[name] is not True]
    if failed:
        raise ValueError("failed gates " + ", ".join(failed))
    if not _positive(row.get("area")):
        raise ValueError("missing area")
    groups = row.get("families")
    if not isinstance(groups, dict) or groups.keys() != families.keys():
        raise ValueError("family mismatch")
    measured = {}
    for name, samples in groups.items():
        if (not isinstance(samples, list) or not samples
                or not all(isinstance(s, dict) and s.get("status", "PASS") == "PASS"
                           and all(_positive(s.get(k)) for k in ("work", "seconds", "energy"))
                           for s in samples)):
            raise ValueError("incomplete samples for " + name)
        work, seconds, energy = (math.fsum(s[k] for s in samples)
                                 for k in ("work", "seconds", "energy"))
        value = dict(throughput=work/seconds, power_w=energy/seconds,
                     latency_ns=seconds/len(samples)*1e9)
        if not all(map(_positive, value.values())):
            raise ValueError("unrepresentable measurement")
        measured[name] = value
    return dict(area_um2=row["area"], families=measured)


def _metric(predicted, values, reason="no complete physical run"):
    """Signed errors use prediction minus measurement, relative to measurement."""
    result = dict(predicted=predicted, measured=None, error=None, relative_error=None,
                  absolute_relative_error=None, reason=reason)
    if values:
        measured = median(values)
        if not _positive(measured):
            result["reason"] = "unrepresentable median"
            return result
        error = predicted-measured
        result.update(measured=measured, error=error)
        relative = error / measured
        if math.isfinite(relative):
            result.update(relative_error=relative, absolute_relative_error=abs(relative), reason=None)
        else:
            result["reason"] = "unrepresentable relative error"
    return result


def compare(forecast, snapshot):
    """Compare a parsed forecast to one raw checkpoint, independent of target or score.

    Use the median of each metric over all complete runs that passed every gate.
    Multiple cases per family share a time denominator for rate and power. Latency
    is mean case duration within each run. The fixed-clock flow never measures Fmax.
    """
    forecast = forecast if isinstance(forecast, dict) else {}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    result = dict(forecast_status=forecast.get("status", "MISSING"),
                  snapshot_status=snapshot.get("status", "MISSING"),
                  valid_runs=[], excluded_runs={}, families={})
    if result["forecast_status"] != "VALID":
        return dict(result, reason="no valid forecast")
    fields = {key: forecast.get(key) for key in ("area_um2", "fmax_mhz", "families")}
    families = fields["families"]
    if not _valid(fields, families):
        return dict(result, forecast_status="INVALID", reason="malformed forecast")
    runs = snapshot.get("runs")
    accepted = []
    if result["snapshot_status"] == "PASS" and isinstance(runs, dict):
        for key in sorted(runs):
            try:
                data = _physical(runs[key], families)
            except (ValueError, OverflowError) as err:
                result["excluded_runs"][key] = str(err)
            else:
                result["valid_runs"].append(key)
                accepted.append(data)
    result["area_um2"] = _metric(forecast["area_um2"], [r["area_um2"] for r in accepted])
    result["fmax_mhz"] = _metric(forecast["fmax_mhz"], [], "fixed-clock flow does not measure Fmax")
    for name, predictions in families.items():
        result["families"][name] = {
            k: _metric(predictions[k], [r["families"][name][k] for r in accepted])
            for k in _FIELDS}
    return result
