"""Reference calibration, unscored diagnostics and paired task comparisons.

Only the Model PPA engine scores a batch. Calibration evaluates the physical
evidence for a proposed reference before it can be admitted.
"""
from collections import Counter
from math import exp, fsum, isclose, log, log1p
from random import Random
from statistics import fmean, median
from sys import float_info

from .contracts import TASKS
from .protocol import require

PROTOCOL = "intuiarch.score/v2"
FULL_TASKS = frozenset(TASKS)
FAILURES = {"NO_SUBMISSION", "BUDGET_EXCEEDED", "COMPILE_FAIL", "BEHAVIOR_FAIL",
            "MECHANISM_FAIL", "INSUFFICIENT_EVIDENCE", "QOS_FAIL", "PHYSICAL_FAIL"}
GATES = ("post_route", "macro_power", "activity", "transactions", "routed",
         "setup", "hold", "constrained", "electrical", "drc", "resources", "qos")
WEIGHTS = (10, 25, 40)
POINTS = ("C0", "C1", "C2", "C3", "C4")


def _number(value, name, *, zero=False):
    require(type(value) in (int, float) and abs(value) <= float_info.max and
            (value >= 0 if zero else value > 0), f"invalid {name}")
    return value


def _log_utility(x):
    """log(x² / (1+x²)), stable for ratios outside the range of sqrt(float)."""
    _number(x, "PPA ratio")
    if x < 1:
        return 2 * log(x) - log1p(x * x)
    return -log1p((1 / x) ** 2)


def validate_target(target):
    """Validate the reference targets for one task."""
    require(isinstance(target, dict), "missing target")
    _number(target.get("area"), "area target")
    _number(target.get("area_max"), "area limit")
    runs, families = target.get("runs"), target.get("families")
    require(isinstance(runs, list) and len(runs) in (1, 3) and
            all(isinstance(r, str) and r for r in runs) and len(set(runs)) == len(runs),
            "expected one or three distinct physical runs")
    require(isinstance(families, dict) and families, "missing family targets")
    for name, family in families.items():
        require(isinstance(name, str) and name and isinstance(family, dict), "invalid family")
        for field in ("throughput", "throughput_min", "power", "power_max", "weight"):
            _number(family.get(field), f"{name} {field}")
        require(family["weight"] <= 1, f"excess weight for {name}")
        if "samples" in family:
            require(type(family["samples"]) is int and family["samples"] > 0, "invalid sample count")
    require(isclose(fsum(f["weight"] for f in families.values()), 1, rel_tol=1e-12),
            "family weights must sum to one")


def _family(samples, target):
    require(isinstance(samples, list) and samples, "missing samples")
    require(len(samples) == target.get("samples", len(samples)), "wrong sample count")
    for sample in samples:
        require(isinstance(sample, dict), "invalid sample")
        for field in ("work", "seconds", "energy"):
            _number(sample.get(field), field)
    work, seconds, energy = (fsum(s[k] for s in samples) for k in ("work", "seconds", "energy"))
    t = _number(work / seconds, "throughput")
    p = _number(energy / seconds, "power")
    return dict(work=work, seconds=seconds, energy=energy, throughput=t, power=p,
                energy_per_work=_number(energy / work, "energy per work"),
                worst_throughput=min(_number(s["work"] / s["seconds"], "rate") for s in samples),
                peak_power=max(_number(s["energy"] / s["seconds"], "power") for s in samples),
                xT=_number(t / target["throughput"], "xT"), xP=_number(target["power"] / p, "xP"))


def _failure(status, detail):
    require(status in FAILURES or status == "INFRA_ERROR", f"unknown status {status}")
    return dict(status=status, detail=detail, score=None if status == "INFRA_ERROR" else 0.0)


def _physical_run(record, target):
    if record["status"] != "PASS":
        return _failure(record["status"], record.get("detail", ""))
    gates = record["gates"]
    require(isinstance(gates, dict) and set(gates) == set(GATES)
            and all(type(v) is bool for v in gates.values()), "invalid physical gates")
    failed = [key for key in GATES if not gates[key]]
    if failed:
        if not gates["post_route"] or not gates["macro_power"]:
            status = "INFRA_ERROR"
        elif not gates["activity"] or not gates["transactions"]:
            status = "INSUFFICIENT_EVIDENCE"
        elif not gates["qos"]:
            status = "QOS_FAIL"
        else:
            status = "PHYSICAL_FAIL"
        return _failure(status, ", ".join(failed)) | dict(gates=gates)

    area = _number(record["area"], "area")
    xA = _number(target["area"] / area, "xA")
    goals, data = target["families"], record["families"]
    require(isinstance(data, dict) and data.keys() == goals.keys(), "family set mismatch")
    families = {name: _family(data[name], goals[name]) for name in sorted(goals)}
    result = dict(gates=gates, area=area, xA=xA, families=families)
    limits = ["area_max"] if area > target["area_max"] else []
    for name, f in families.items():
        if f["worst_throughput"] < goals[name]["throughput_min"]:
            limits.append(f"{name} throughput_min")
        if f["peak_power"] > goals[name]["power_max"]:
            limits.append(f"{name} power_max")
    if limits:
        return result | _failure("QOS_FAIL" if "throughput_min" in limits[0] else "PHYSICAL_FAIL",
                                 ", ".join(limits))

    terms = (goals[name]["weight"] * (0.50 * _log_utility(f["xT"]) +
                                       0.25 * _log_utility(f["xP"]))
             for name, f in families.items())
    return result | dict(status="PASS", score=100 * exp(fsum(terms) + 0.25 * _log_utility(xA)))


def snapshot(record, target=None):
    """Score whole paired runs. Missing measurement evidence blocks the batch."""
    try:
        if record["status"] != "PASS":
            return _failure(record["status"], record.get("detail", ""))
        if target is None:
            return dict(status="PASS", detail=record.get("detail", ""), score=None)
        validate_target(target)
        raw = record["runs"]
        require(isinstance(raw, dict) and set(raw) == set(target["runs"]), "run set mismatch")
        runs = {name: _physical_run(raw[name], target) for name in target["runs"]}
        # Bind the native artifacts as well as derived values during offline replay.
        for name, run in runs.items():
            if "manifest_sha256" in raw[name]:
                run["manifest_sha256"] = raw[name]["manifest_sha256"]
        if any(r["status"] == "INFRA_ERROR" for r in runs.values()):
            return _failure("INFRA_ERROR", "physical evidence unavailable") | dict(runs=runs)
        if sum(r["status"] == "PASS" for r in runs.values()) <= len(runs) // 2:
            return _failure("PHYSICAL_FAIL", "insufficient passing runs") | dict(runs=runs)
        return dict(status="PASS", score=median(r["score"] for r in runs.values()), runs=runs)
    except (KeyError, TypeError, ValueError, ArithmeticError) as err:
        return _failure("INFRA_ERROR", f"invalid measurement: {err}")


def _diagnostic(row):
    points = {k: snapshot(row.get(k)) for k in POINTS if k in row or k in ("C0", "C4")}
    a, b = points["C0"]["status"] == "PASS", points["C4"]["status"] == "PASS"
    complete = all(p["status"] != "INFRA_ERROR" for p in points.values())
    return dict(task=row["task"], trial=row["trial"], cost=row.get("cost", {}), **points,
                status="DIAGNOSTIC" if complete else "INFRA_ERROR",
                repaired=(not a and b) if complete else None,
                regressed=(a and not b) if complete else None,
                score=None, delta=None, sensitivity={}, process_quality=None)


def _counts(rows):
    complete = all(r["status"] != "INFRA_ERROR" for r in rows)
    result = dict(denominator=len(rows), score=None, delta=None, delta_both_valid=None, sensitivity={},
                  repair_rate=fmean(r["repaired"] for r in rows) if complete else None,
                  regression_rate=fmean(r["regressed"] for r in rows) if complete else None)
    for k in ("C0", "C4"):
        counts = Counter(r[k]["status"] for r in rows)
        result[k + "_counts"] = dict(counts)
        result[k + "_pass_rate"] = counts["PASS"] / len(rows) if complete else None
        result[k + "_score"] = None
    return result


def diagnostics(trials, rows):
    """Report completion rates for a Model cohort without admitted targets."""
    matrix = {}
    for row in rows:
        task, trial = row["task"], row["trial"]
        require(task in TASKS and type(trial) is int and 1 <= trial <= trials, "unplanned trial")
        require((task, trial) not in matrix, "duplicate trial")
        matrix[task, trial] = row
    records = [_diagnostic(matrix.get((t, i), dict(task=t, trial=i)))
               for t in TASKS for i in range(1, trials + 1)]
    groups = {t: _counts([r for r in records if r["task"] == t]) | dict(contribution=None)
              for t in TASKS}
    costs = {}
    for name in sorted({k for row in records for k in row["cost"]}):
        values = [_number(r["cost"][name], name, zero=True)
                  for r in records if r["cost"].get(name) is not None]
        costs[name] = dict(reported=len(values), total=fsum(values) if values else None)
    blocked = any(r["status"] == "INFRA_ERROR" for r in records)
    return dict(protocol=PROTOCOL, profile="Model diagnostic",
                status="INFRA_ERROR" if blocked else "DIAGNOSTIC",
                tasks=groups, rows=records, costs=costs, **_counts(records))


def paired(left, right, *, draws=2000, seed=0):
    """Left minus right on common tasks. Resample domains jointly, trials independently."""
    require(type(draws) is int and draws > 0, "invalid bootstrap size")
    require(left["status"] == right["status"] == "PASS", "unscored comparison")
    tasks = sorted(left["tasks"].keys() & right["tasks"].keys())
    require(tasks, "no common tasks")
    diffs = {t: left["tasks"][t]["score"] - right["tasks"][t]["score"] for t in tasks}
    samples = [([r["score"] for r in left["rows"] if r["task"] == t],
                [r["score"] for r in right["rows"] if r["task"] == t]) for t in tasks]
    rng = Random(seed)

    def resample(pair):
        a, b = pair
        return fmean(rng.choices(a, k=len(a))) - fmean(rng.choices(b, k=len(b)))

    boot = sorted(fmean(resample(rng.choice(samples)) for _ in tasks) for _ in range(draws))
    omit = {t: fmean(d for k, d in diffs.items() if k != t) for t in tasks} if len(tasks) > 1 else {}
    return dict(mean_delta=fmean(diffs.values()), task_deltas=diffs,
                wins=sum(d > 0 for d in diffs.values()), ties=sum(d == 0 for d in diffs.values()),
                losses=sum(d < 0 for d in diffs.values()), leave_one_out=omit, draws=draws, seed=seed,
                ci95=[boot[(draws - 1) // 40], boot[(39 * draws - 1) // 40]])
