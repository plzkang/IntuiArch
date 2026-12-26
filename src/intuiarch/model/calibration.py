"""Pre-contest, task-local feasibility and joint PPA calibration.

This function consumes operator-verified evidence. It cannot authenticate a
reviewer, a license or a purportedly independent design from a digest. The
operator binds the reviews to the submission inventory before solver access.
Only predeclared external references may be used, one per design root.
No entrant's measurement or leaderboard score is an input.

Without an engineering goal, use a weighted medoid in log space. Equal weight is given first
to lineages, then to distinct feasible designs within a lineage, then to their
successful paired routing runs. Axis weights match the score. The selected
area and all family targets come from one actual, complete physical run.
"""
from collections import Counter
from math import fsum, log
import re
from statistics import median
from sys import float_info

from .. import scoring
from ..protocol import digest, encode, require

RUNS = ("1", "2", "3")
REVIEWS = ("independence", "license", "platform", "workloads", "physical_repeatability")
POLICY = "intuiarch.calibration/v3"


def _sha(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def _bounds(families, limits):
    """Soft targets of one are placeholders solely to reuse the hard-gate evaluator."""
    if limits is None:
        # Inspect measured points without making up publication limits. These
        # bounds are never emitted as a scoring target.
        return dict(area=1, area_max=float_info.max, runs=list(RUNS),
                    families={name: dict(throughput=1, power=1, weight=1/len(families),
                                        throughput_min=5e-324, power_max=float_info.max)
                              for name in families})
    require(isinstance(limits, dict) and isinstance(limits.get("families"), dict)
            and set(limits["families"]) == set(families), "missing frozen hard limits")
    target = dict(area=1, area_max=limits["area_max"], runs=list(RUNS), families={})
    for name in families:
        spec = limits["families"][name]
        target["families"][name] = dict(throughput=1, power=1, weight=1/len(families),
                                        throughput_min=spec["throughput_min"],
                                        power_max=spec["power_max"], samples=spec.get("samples", 1))
    scoring.validate_target(target)
    return target


def _vector(run):
    fields = [(.25, log(run["area"]))]
    groups = run["families"]
    for name in sorted(groups):
        fields.append((.5/len(groups), log(groups[name]["throughput"])))
        fields.append((.25/len(groups), log(groups[name]["power"])))
    return fields


def _medoid(feasible):
    counts = Counter(candidate["lineage"] for candidate in feasible.values())
    points = []
    for submission, design in sorted(feasible.items()):
        good = design["runs"]
        weight = 1 / (len(counts)*counts[design["lineage"]]*len(good))
        for rid, run in sorted(good.items()):
            points.append((submission, rid, weight, _vector(run)))

    def distance(candidate):
        return fsum(other[2]*fsum(w*abs(x-y) for (w, x), (_, y) in
                                  zip(candidate[3], other[3], strict=True)) for other in points)

    submission, rid, _, _ = min(points, key=distance)
    return submission, rid


def _audit_controls(task, controls, feasible, inventory):
    """Cross-check actual outcome classes, trace references and a measured tradeoff."""
    require(controls["task"] == task, "review task mismatch")
    require(controls["inventory_sha256"] == inventory, "unreviewed calibration inventory")
    review = controls["reviews"]
    require(all(_sha(review.get(k)) for k in REVIEWS), "missing external review evidence")
    traces = set()

    def expect(result, status):
        require(result.get("status") == status, f"expected control outcome {status}")
        trace = result.get("trace_sha256")
        require(_sha(trace) and trace not in traces, "missing or duplicate control trace")
        traces.add(trace)

    faults = controls["faults"]
    require(isinstance(faults, dict) and faults and all(isinstance(k, str) and k.strip()
                                                       for k in faults),
            "missing directed functional mutants")
    for fault in faults.values():
        expect(fault, "BEHAVIOR_FAIL")
    mechanisms = controls["mechanisms"]
    require(isinstance(mechanisms, dict) and len(mechanisms) >= 3 and
            all(isinstance(k, str) and k.strip() for k in mechanisms),
            "need three interacting mechanisms")
    for probe in mechanisms.values():
        expect(probe["trigger"], "PASS")
        expect(probe["disabled"], "MECHANISM_FAIL")
        expect(probe["neutral"], "PASS")
    contrast = controls["contrast"]
    fast, slow = feasible[contrast["fast"]], feasible[contrast["slow"]]
    family = contrast["family"]
    require(fast["lineage"] != slow["lineage"], "tradeoff needs two independent designs")

    def measured(point, axis):
        return median((r["area"] if axis == "area" else r["families"][family][axis])
                      for r in point["runs"].values())

    require(measured(fast, "throughput") > measured(slow, "throughput") and
            any(measured(fast, axis) > measured(slow, axis) for axis in ("power", "area")),
            "missing measured throughput vs cost tradeoff")


def inventory_hash(candidates):
    """Commit to the whole labelled cohort, including failures and rollbacks."""
    return digest(encode(sorted(candidates, key=encode)))


def proposed_target(families, limits, goal):
    """A workload or interface requirement can supply the entire soft target."""
    require(goal.get("basis") in ("workload","interface","engineering-budget"),
            "missing engineering basis")
    rationale = goal["rationale"]
    require(all(isinstance(rationale.get(k),str) and rationale[k].strip()
                for k in ("throughput","power","area")), "explain the three target axes")
    require(set(goal["families"])==set(families),"goal family mismatch")
    bounds = _bounds(families,limits)
    bounds["area"] = goal["area"]
    for name,family in bounds["families"].items():
        for axis in ("throughput","power"):
            family[axis] = goal["families"][name][axis]
    scoring.validate_target(bounds)
    require(bounds["area"] <= bounds["area_max"] and
            all(f["power"] <= f["power_max"] and f["throughput"] >= f["throughput_min"]
                for f in bounds["families"].values()),"goal violates the hard limits")
    return bounds


def witnesses(feasible, bounds):
    """A joint point must be reached in a majority of one design's paired runs."""
    result = {}
    for submission, design in sorted(feasible.items()):
        hits = {}
        for rid, run in sorted(design["runs"].items()):
            if run["area"] <= bounds["area"] and all(
                    run["families"][k]["throughput"] >= g["throughput"] and
                    run["families"][k]["power"] <= g["power"] for k,g in bounds["families"].items()):
                hits[rid] = run["manifest_sha256"]
        if len(hits) >= 2:
            result[submission] = hits
    return result


def calibrate(task, families, candidates, controls=None, *, goal=None):
    """Return admission, rejection reasons and a reproducible target or None.

    controls['limits'] contains area_max and per-family power_max,
    throughput_min and optional samples. Reviews and observed controls follow
    the example in tests/test_model_calibration.py. On any infrastructure gap
    the target stays unset. Ordinary design failures remain in the inventory.
    """
    result = dict(protocol=POLICY, task=task, target=None, admitted=False, reasons=[],
                  candidates=[], feasible=0, lineages=0, provisional=None)
    reasons = result["reasons"]
    try:
        require(task in scoring.FULL_TASKS, "unknown task")
        require(not isinstance(families, (str, bytes)), "invalid workload families")
        families = sorted(families)
        require(len(set(families)) == len(families) >= 4 and
                all(isinstance(f, str) and f for f in families), "need distinct workload families")
        require(isinstance(candidates, list), "invalid calibration pool")
        if not candidates:
            reasons.append("missing independent calibration samples")
        if controls is None:
            controls = {}
        require(isinstance(controls, dict), "invalid admission controls")
        if controls.get("limits") is None:
            reasons.append("missing frozen hard limits and admission controls")
        bounds = _bounds(families, controls.get("limits"))
        feasible, seen, owners, roots = {}, {}, set(), set()
        work = None
        for candidate in candidates:
            require(candidate.get("purpose") == "external-reference" and
                    "checkpoint" not in candidate and "cohort" not in candidate,
                    "solver trajectories cannot set targets")
            submission, lineage = candidate["submission"], candidate["lineage"]
            root = candidate.get("root_sha256")
            require(_sha(submission) and _sha(root), "invalid submission or design root")
            require(candidate.get("task", task) == task, "incorrect task")
            require(isinstance(lineage, str) and lineage.strip() == lineage and lineage,
                    "missing design lineage")
            record = candidate["snapshot"]
            require(record.get("submission", submission) == submission,
                    "snapshot submission mismatch")
            identity = lineage, root, digest(encode(record))
            if submission in seen:
                require(seen[submission] == identity, "inconsistent duplicate submission")
                continue
            require(root not in roots, "multiple variants of one design root")
            roots.add(root)
            seen[submission] = identity
            report = scoring.snapshot(record, bounds)
            require(report["status"] != "INFRA_ERROR",
                    "invalid physical evidence: " + report.get("detail", ""))
            row = dict(submission=submission, lineage=lineage, status=report["status"], runs={})
            result["candidates"].append(row)
            for rid, run in report.get("runs", {}).items():
                manifest = run.get("manifest_sha256")
                require(_sha(manifest) and manifest not in owners,
                        "missing or reused physical manifest")
                owners.add(manifest)
                row["runs"][rid] = dict(status=run["status"], manifest_sha256=manifest)
                if run["status"] == "PASS":
                    # Equal aggregate work alone cannot prove that the same
                    # ordered inputs were delivered across paired runs.
                    units = {k: [s["work"] for s in samples] for k, samples in
                             record["runs"][rid]["families"].items()}
                    require(work is None or units == work, "unequal useful work")
                    work = units
            if report["status"] == "PASS":
                feasible[submission] = dict(lineage=lineage, runs={
                    rid: r for rid, r in report["runs"].items() if r["status"] == "PASS"})
        result["candidates"].sort(key=lambda x: x["submission"])
        result["inventory_sha256"] = inventory_hash(candidates)
        result["feasible"] = len(feasible)
        result["lineages"] = len({d["lineage"] for d in feasible.values()})
        if goal is not None:
            bounds = proposed_target(families,controls.get("limits"),goal)
            hits = witnesses(feasible,bounds)
            result.update(method="fixed engineering goal",goal_sha256=digest(encode(goal)),
                          reached=bool(hits),witnesses=hits)
            if not hits:
                reasons.append("no single design reaches the joint goal on two runs")
            choice = dict(witnesses=hits)
        else:
            if result["feasible"] < 3:
                reasons.append("need three feasible calibration designs, routing repeats excluded")
            if not feasible:
                reasons.append("need two independent design lineages")
                return result
            submission,rid = _medoid(feasible)
            selected = feasible[submission]["runs"][rid]
            choice = dict(submission=submission,run=rid,manifest_sha256=selected["manifest_sha256"])
            result["method"] = "lineage-balanced weighted log-L1 medoid"
            result["provisional"] = dict(**choice,area=selected["area"],families={
                k:dict(throughput=f["throughput"],power=f["power"])
                for k,f in selected["families"].items()})
            bounds["area"] = selected["area"]
            for name,family in bounds["families"].items():
                for axis in ("throughput","power"):
                    family[axis] = selected["families"][name][axis]
        if result["lineages"] < 2:
            reasons.append("need two independent design lineages")
        if reasons:
            return result
        _audit_controls(task, controls, feasible, result["inventory_sha256"])
        scoring.validate_target(bounds)
        result.update(admitted=True, target=bounds, controls_sha256=digest(encode(controls)),
                      selected=choice)
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        reasons.append(f"incomplete or invalid calibration: {exc}")
    return result
