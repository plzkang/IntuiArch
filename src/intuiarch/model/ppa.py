"""Pure Model PPA replay. Timing and power refer to the same 50 MHz work window.

The caller authenticates the plan, its optional external references, the sealed
task inputs, and the route manifests. This module never estimates a reference
from submissions. Raw scores are dimensional and are only averaged within task.
"""
from collections import Counter
from copy import deepcopy
from math import exp, fsum, isclose, log
import re
from statistics import median
from sys import float_info

from ..protocol import require
from ..scoring import FAILURES, FULL_TASKS, GATES, POINTS, WEIGHTS
from . import scale

PROTOCOL = "intuiarch.ppa/v2"
MEASUREMENT_HZ = 50_000_000
RUNS = ("1", "2", "3")
LIMITS = ("power_max", "throughput_min", "latency_max_ns")


def _number(value, name, *, zero=False, signed=False):
    require(type(value) in (int, float) and abs(value) <= float_info.max and
            (signed or value > 0 or (zero and value == 0)), f"invalid {name}")
    return value


def _keys(value, expected, name):
    require(isinstance(value, dict) and set(value) == set(expected), f"invalid {name} fields")


def _names(families):
    require(not isinstance(families, (str, bytes)) and hasattr(families, "__iter__"),
            "invalid family list")
    names = list(families)
    require(len(names) == 4 and all(isinstance(k, str) and k and k.strip() == k for k in names)
            and len(set(names)) == 4, "expected four distinct workload families")
    return sorted(names)


def policy(families, alpha=1.0, *, area_max=None, power_max=None, throughput_min=None,
           latency_max_ns=None, target_clock_hz=None, reference=None, contract_task=None, single=False):
    """Freeze one task's policy. Each family limit may be a scalar or partial mapping.

    Model batches use contract_task for bounded, dimensionless scores.
    An optional external reference is {area: square micrometres, families: {name: {throughput:
    work/s, power: W}}}. It sets only the scale. The optional clock floor tests
    the measured operating point. No Fmax is extrapolated from slack.
    """
    names = _names(families)
    limits = dict(power_max=power_max, throughput_min=throughput_min, latency_max_ns=latency_max_ns)
    for field, v in limits.items():
        if isinstance(v, dict):
            require(v.keys() <= set(names), f"unknown family in {field}")
    records = {k: {key: v.get(k) if isinstance(v, dict) else v for key,v in limits.items()}
               for k in names}
    result = dict(protocol=PROTOCOL, alpha=alpha, measurement_hz=MEASUREMENT_HZ,
                  target_clock_hz=target_clock_hz, area_max=area_max, runs=["1"] if single else list(RUNS),
                  families=records, reference=deepcopy(reference),
                  scale=scale.contract(contract_task) if contract_task is not None else None)
    validate(result)
    return result


def _joint(area, families, alpha):
    # Mean of log(T**alpha / sqrt(P*A)) avoids an intermediate product of
    # four family scores or a potentially overflowing power-area product.
    terms = (alpha * log(families[k]["throughput"]) - 0.5 * log(families[k]["power"])
             for k in sorted(families))
    return _number(exp(fsum(terms) / 4 - 0.5 * log(area)), "PPA score")


def validate(policy):
    """Reject malformed locks, including unknown or silently omitted budgets."""
    _keys(policy, ("protocol", "alpha", "measurement_hz", "target_clock_hz", "area_max",
                   "families", "runs", "reference", "scale"), "policy")
    require(policy["protocol"] == PROTOCOL, "unknown PPA protocol")
    require(policy["runs"] in (["1"], list(RUNS)), "expected seed 1 or all three locked route IDs")
    require(policy["measurement_hz"] == MEASUREMENT_HZ, "expected 50 MHz measurement")
    _number(policy["alpha"], "alpha")
    for key in ("area_max", "target_clock_hz"):
        if policy[key] is not None:
            _number(policy[key], key)
    groups = policy["families"]
    require(isinstance(groups, dict), "missing family policies")
    for name in _names(groups):
        _keys(groups[name], LIMITS, name)
        for field, v in groups[name].items():
            if v is not None:
                _number(v, f"{name} {field}")
    ref = policy["reference"]
    spec = policy["scale"]
    if spec is not None:
        require(ref is None and isinstance(spec, dict) and isinstance(spec.get("task"), str)
                and spec["task"] in FULL_TASKS
                and spec == scale.contract(spec["task"]) and spec["cycles"].keys() == groups.keys(),
                "invalid contract scale")
    if ref is not None:
        _keys(ref, ("area", "families"), "reference")
        _number(ref["area"], "reference area")
        _keys(ref["families"], groups, "reference family")
        for name, item in ref["families"].items():
            _keys(item, ("throughput", "power"), f"reference {name}")
            for key,v in item.items():
                _number(v, f"reference {name} {key}")


def _failure(status, detail):
    require(status == "INFRA_ERROR" or status in FAILURES, f"unknown status {status}")
    value = None if status == "INFRA_ERROR" else 0.0
    return dict(status=status, detail=detail, score=value, raw_score=value)


def _family(samples):
    require(isinstance(samples, list) and len(samples) == 1, "expected one work window")
    sample = samples[0]
    require(isinstance(sample, dict) and sample.get("status", "PASS") == "PASS",
            "invalid family measurement")
    work, seconds, energy, latency = (_number(sample.get(k), k) for k in
                                      ("work", "seconds", "energy", "latency_ns"))
    # Derive the exact window from whole 20 ns cycles. Allow floating-point
    # roundoff in the conversion from seconds, never a fractional clock edge.
    cycles = round(seconds * MEASUREMENT_HZ)
    window_ns = cycles * (1_000_000_000 // MEASUREMENT_HZ)
    require(cycles > 0 and isclose(seconds, cycles / MEASUREMENT_HZ, rel_tol=1e-12)
            and isclose(latency, window_ns, rel_tol=1e-12), "inconsistent latency_ns or clock")
    power = _number(energy / seconds, "power")
    if "activity" in sample:
        activity = sample["activity"]
        require(isinstance(activity,dict) and activity.get("duration_ns") == window_ns
                and activity.get("clock_toggles") == cycles*2, "inconsistent activity window")
    if "power" in sample:
        watts = _number(sample["power"]["total"]["total_w"], "native total power")
        require(isclose(watts,power,rel_tol=1e-12), "inconsistent power and energy")
    return dict(work=work, seconds=seconds, energy=energy, latency_ns=window_ns, cycles=cycles,
                throughput=_number(work / seconds, "throughput"), power=power,
                energy_per_work=_number(energy / work, "energy per work"))


def _run(record, config, reference_score):
    if record["status"] != "PASS":
        return _failure(record["status"], record.get("detail", ""))
    gates = record["gates"]
    _keys(gates, GATES, "physical gate")
    require(all(type(v) is bool for v in gates.values()), "invalid physical gate")
    failed = [name for name in GATES if not gates[name]]
    for gate in ("setup", "hold"):
        key = gate + "_ns"
        if key in record and _number(record[key], key, signed=True) < 0 and gate not in failed:
            failed.append(gate)
    if "drc_violations" in record:
        violations = record["drc_violations"]
        require(type(violations) is int and violations >= 0, "invalid DRC count")
        if violations and "drc" not in failed:
            failed.append("drc")
    if failed:
        if not gates["post_route"] or not gates["macro_power"]:
            status = "INFRA_ERROR"
        elif not gates["transactions"] or not gates["activity"]:
            status = "INSUFFICIENT_EVIDENCE"
        elif not gates["qos"]:
            status = "QOS_FAIL"
        else:
            status = "PHYSICAL_FAIL"
        return _failure(status, ", ".join(failed)) | dict(gates=gates)

    area = _number(record["area"], "area")
    _keys(record["families"], config["families"], "workload family")
    families = {k:_family(record["families"][k]) for k in sorted(config["families"])}
    result = dict(gates=gates, area=area, families=families)
    physical, qos = [], []
    if config["area_max"] is not None and area > config["area_max"]:
        physical.append("area_max")
    if config["target_clock_hz"] is not None and MEASUREMENT_HZ < config["target_clock_hz"]:
        physical.append("target_clock_hz")
    for name, row in families.items():
        limits = config["families"][name]
        # Avoid two floating-point round trips at exact budget boundaries.
        # _family already cross-checked the native watts and whole clock edges.
        sample = record["families"][name][0]
        watts = sample["power"]["total"]["total_w"] if "power" in sample else row["power"]
        speed = row["work"] * MEASUREMENT_HZ / row["cycles"]
        if limits["power_max"] is not None and watts > limits["power_max"]:
            physical.append(name + " power_max")
        if limits["throughput_min"] is not None and speed < limits["throughput_min"]:
            qos.append(name + " throughput_min")
        if limits["latency_max_ns"] is not None and row["latency_ns"] > limits["latency_max_ns"]:
            qos.append(name + " latency_max_ns")
    if physical or qos:
        return result | _failure("PHYSICAL_FAIL" if physical else "QOS_FAIL",
                                 ", ".join(physical + qos))
    raw = _joint(area, families, config["alpha"])
    if config["scale"] is not None:
        score = scale.points(config["scale"], area, families, config["alpha"])
    else:
        score = raw if reference_score is None else _number(raw / reference_score * 100, "scaled score")
    return result | dict(status="PASS", raw_score=raw, score=score)


def snapshot(record, policy):
    """Score the locked route set, retaining zeros from design failures."""
    try:
        validate(policy)
        if record["status"] != "PASS":
            return _failure(record["status"], record.get("detail", ""))
        ref = policy["reference"]
        baseline = None if ref is None else _joint(ref["area"], ref["families"], policy["alpha"])
        _keys(record["runs"], policy["runs"], "run")
        runs, manifests = {}, set()
        for name in policy["runs"]:
            run = record["runs"][name]
            try:
                runs[name] = _run(run, policy, baseline)
                if "manifest_sha256" in run:
                    manifest = run["manifest_sha256"]
                    require(isinstance(manifest,str) and re.fullmatch("[0-9a-f]{64}",manifest)
                            and manifest not in manifests, "invalid or reused route manifest")
                    manifests.add(manifest)
                    runs[name]["manifest_sha256"] = manifest
            except (KeyError, TypeError, ValueError, ArithmeticError) as err:
                runs[name] = _failure("INFRA_ERROR", f"invalid measurement: {err}")
        if any(r["status"] == "INFRA_ERROR" for r in runs.values()):
            return _failure("INFRA_ERROR", "physical evidence unavailable") | dict(runs=runs)
        if sum(r["status"] == "PASS" for r in runs.values()) <= len(runs)//2:
            return _failure("PHYSICAL_FAIL", "insufficient passing runs") | dict(runs=runs)
        return dict(status="PASS", raw_score=median(r["raw_score"] for r in runs.values()),
                    score=median(r["score"] for r in runs.values()), runs=runs, reference_score=baseline)
    except (KeyError, TypeError, ValueError, ArithmeticError) as err:
        return _failure("INFRA_ERROR", f"invalid measurement: {err}")


def _trajectory(row, config):
    points = {k:snapshot(row.get(k),config) for k in POINTS if k in row or k in ("C0","C4")}
    valid = all(p["status"] != "INFRA_ERROR" for p in points.values())
    a,b = points["C0"],points["C4"]
    initial,final = a["status"] == "PASS", b["status"] == "PASS"
    weights = {str(w): (w/100)*a["score"] + ((100-w)/100)*b["score"] for w in WEIGHTS} if valid else {}
    process = None
    if valid and len(points) == len(POINTS):
        process = fsum(points[k]["score"] * (0.125 if k in ("C0","C4") else 0.25) for k in POINTS)
    return dict(task=row["task"], trial=row["trial"], cost=row.get("cost", {}), **points,
                status="PASS" if valid else "INFRA_ERROR",
                repaired=(not initial and final) if valid else None,
                regressed=(initial and not final) if valid else None,
                score=weights.get("25"), sensitivity=weights, process_quality=process,
                raw_score=0.25*a["raw_score"] + 0.75*b["raw_score"] if valid else None,
                delta=b["score"] - a["score"] if valid else None)


def _aggregate(rows, *, task=False, normalized=False, bounded=False):
    """Never form any dimensional cross-task totals, even transiently."""
    complete = all(r["status"] != "INFRA_ERROR" for r in rows)
    comparable = complete and (task or normalized)
    n = len(rows)

    def mean(key, cohort=rows):
        return fsum(r[key] / len(cohort) for r in cohort) if cohort else None

    both = [r for r in rows if r["C0"]["status"] == r["C4"]["status"] == "PASS"]
    result = dict(denominator=n, normalized=normalized,
                  repair_rate=mean("repaired") if complete else None,
                  regression_rate=mean("regressed") if complete else None,
                  score=mean("score") if comparable else None,
                  delta=mean("delta") if comparable else None,
                  delta_both_valid=mean("delta",both) if comparable else None,
                  sensitivity={str(w):mean(str(w),[r["sensitivity"] for r in rows])
                               for w in WEIGHTS} if comparable else {})
    if task:
        result["raw_score"] = mean("raw_score") if complete else None
    if bounded:
        result.update(score_scale=scale.PROTOCOL, score_bounds=scale.bounds(rows))
    for key in ("C0","C4"):
        points = [r[key] for r in rows]
        counts = Counter(p["status"] for p in points)
        result[key+"_counts"] = dict(counts)
        result[key+"_pass_rate"] = counts["PASS"] / n if complete else None
        result[key+"_score"] = mean("score",points) if comparable else None
        if task:
            result["raw_"+key+"_score"] = mean("raw_score",points) if complete else None
    return result


def summarize(tasks, trials, rows, *, targets, full=False):
    """Report fixed planned slots. Never pool different scoring scales."""
    tasks = list(tasks)
    require(tasks and len(set(tasks)) == len(tasks) and set(tasks) <= FULL_TASKS, "invalid task list")
    require(type(trials) is int and trials > 0, "invalid trial count")
    _keys(targets, tasks, "target")
    for task, config in targets.items():
        validate(config)
        require(config["scale"] is None or config["scale"]["task"] == task,
                "wrong task for contract scale")
    require(len({tuple(c["runs"]) for c in targets.values()}) == 1, "inconsistent routing plans")
    single = targets[tasks[0]]["runs"] == ["1"]
    require(not single or trials == 1, "single-route diagnostics require one trial")
    bounded = all(c["scale"] is not None for c in targets.values())
    if any(c["scale"] is not None for c in targets.values()):
        require(bounded and len({c["alpha"] for c in targets.values()}) == 1,
                "inconsistent contract scales or exponents")
    matrix = {}
    for row in rows:
        task,trial = row["task"],row["trial"]
        require(task in targets and type(trial) is int and 1 <= trial <= trials, "unplanned trial")
        require((task,trial) not in matrix, "duplicate trial")
        matrix[task,trial] = row
    records = [_trajectory(matrix.get((t,i),dict(task=t,trial=i)),targets[t])
               for t in sorted(tasks) for i in range(1,trials+1)]
    normalized = bounded or all(c["reference"] is not None for c in targets.values())
    totals = _aggregate(records, normalized=normalized, bounded=bounded)
    groups = {}
    for t in sorted(tasks):
        group = _aggregate([r for r in records if r["task"] == t], task=True,
                           normalized=bounded or targets[t]["reference"] is not None, bounded=bounded)
        group["contribution"] = (group["score"] / len(tasks)
                                 if normalized and group["score"] is not None else None)
        groups[t] = group
    costs = {}
    for name in sorted({k for r in records for k in r["cost"]}):
        values = [_number(r["cost"][name], name, zero=True) for r in records
                  if r["cost"].get(name) is not None]
        costs[name] = dict(reported=len(values), total=fsum(values) if values else None)
    blocked = any(r["status"] == "INFRA_ERROR" for r in records)
    official = full and set(tasks) == FULL_TASKS and trials == 3
    return dict(protocol=PROTOCOL, profile="Model single" if single else "Model" if official else "Model diagnostic",
                status="INFRA_ERROR" if blocked else "PASS" if normalized and not single else "DIAGNOSTIC",
                tasks=groups, rows=records, costs=costs, **totals)
