"""Blind Model evaluation, independent repeatability checks and publication gates.

Callers authenticate the admitted target lock, independent input seeds and
maintainer identities. An attestation records a reproducible computation and
does not authenticate the operator who supplied it. Only the public projection
may leave the private evaluation environment.
"""
from collections import Counter
from itertools import combinations
from math import isfinite
import re

from .. import scoring
from . import ppa
from ..contracts import TASKS
from ..protocol import digest, encode, require

PROTOCOL = "intuiarch.model-report/v2"
POINTS = ("C0", "C4")
TRIALS = 3


def _sha(obj):
    return digest(encode(obj))


def _positive(x):
    return type(x) in (int,float) and x>0 and isfinite(x)


def _uncalibrated(endpoint):
    """Count complete physical deliveries without inventing reference points."""
    if endpoint.get("status") == "PHYSICAL_FAIL":
        return "PHYSICAL_FAIL"
    if endpoint.get("status") != "PASS" or "runs" not in endpoint:
        return "NOT_RUN"
    runs = endpoint["runs"]
    if not isinstance(runs,dict) or len(runs) not in (1,3):
        return "INFRA_ERROR"
    passed = 0
    names = None
    for run in runs.values():
        if not isinstance(run,dict):
            return "INFRA_ERROR"
        if run.get("status") in scoring.FAILURES:
            continue
        gates = run.get("gates")
        if (run.get("status") != "PASS" or not isinstance(gates,dict)
                or set(gates) != set(scoring.GATES) or not all(type(v) is bool for v in gates.values())
                or not gates["post_route"] or not gates["macro_power"]):
            return "INFRA_ERROR"
        if not all(gates.values()):
            continue
        families = run.get("families")
        if (not _positive(run.get("area")) or not isinstance(families,dict)
                or len(families)<4 or (names is not None and names!=families.keys())):
            return "INFRA_ERROR"
        names = families.keys()
        for samples in families.values():
            if not isinstance(samples,list) or not samples:
                return "INFRA_ERROR"
            for sample in samples:
                if not isinstance(sample,dict) or not all(_positive(sample.get(k))
                                                        for k in ("work","seconds","energy")):
                    return "INFRA_ERROR"
        passed += 1
    return "PASS" if passed>len(runs)//2 else "PHYSICAL_FAIL"


def _evaluate(records, targets):
    if targets is None:
        summary = scoring.diagnostics(TRIALS, records)
    else:
        single = all(t.get("runs") == ["1"] for t in targets.values())
        summary = ppa.summarize(TASKS, 1 if single else TRIALS, records, targets=targets, full=True)
    indexed = {(r["task"],r["trial"]):r for r in records}
    diagnostics = {p:Counter(functional_pass=0,physical_pass=0,physical_attempted=0) for p in POINTS}
    for row in summary["rows"]:
        original = indexed.get((row["task"],row["trial"]),{})
        for point in POINTS:
            raw = original.get(point) or {}
            value = row[point]
            functional = raw.get("status") in ("PASS","PHYSICAL_FAIL")
            if targets is None:
                physical = _uncalibrated(raw)
            else:
                physical = value["status"] if functional else "NOT_RUN"
            value["physical"] = physical
            value["submission"] = raw.get("submission")
            if physical == "INFRA_ERROR":
                summary["status"] = "INFRA_ERROR"
            diagnostics[point]["functional_pass"] += int(functional)
            diagnostics[point]["physical_pass"] += int(physical=="PASS")
            diagnostics[point]["physical_attempted"] += int(physical!="NOT_RUN")
    summary["diagnostics"] = {k:dict(v) for k,v in diagnostics.items()}
    return summary


def _compare(system, primary, review):
    """Align by planned slot. Never substitute a better review score."""
    differences = []
    for a,b in zip(primary["rows"],review["rows"],strict=True):
        for point in POINTS:
            x,y = a[point],b[point]
            require(x["submission"]==y["submission"] or "INFRA_ERROR" in (x["status"],y["status"]),
                    "review submission differs from the sealed submission")
            if (x["status"],x["physical"]) != (y["status"],y["physical"]):
                differences.append(dict(system=system,task=a["task"],trial=a["trial"],checkpoint=point,
                                        primary=x["status"],review=y["status"],
                                        primary_physical=x["physical"],review_physical=y["physical"]))
    return differences


def _stability(primary, review):
    """Private review-minus-primary deltas and strict reversals before rounding."""
    deltas = {}
    for system, first in primary.items():
        second = review[system]
        deltas[system] = dict(
            score=second["score"] - first["score"],
            tasks={t:second["tasks"][t]["score"] - group["score"]
                   for t,group in first["tasks"].items()})
    reversals = []
    for left,right in combinations(primary,2):
        a = primary[left]["score"] - primary[right]["score"]
        b = review[left]["score"] - review[right]["score"]
        if a < 0 < b or b < 0 < a:
            reversals.append(dict(left=left,right=right,primary_margin=a,review_margin=b))
    return deltas,reversals


def _attest(records, evidence_hash, result_hash):
    """Check operator-provided records against this specific replay."""
    require(isinstance(records,list), "expected a list of replay attestations")
    names = set()
    for record in records:
        require(isinstance(record,dict), "invalid replay attestation")
        reviewer = record.get("reviewer")
        require(isinstance(reviewer,str) and reviewer and reviewer==reviewer.strip(),
                "missing independent reviewer")
        require(reviewer.casefold() not in names, "duplicate reviewer")
        require(record.get("evidence_sha256")==evidence_hash and record.get("result_sha256")==result_hash,
                "stale or inconsistent replay attestation")
        names.add(reviewer.casefold())
    return len(names)


def _projection(summary, ranked):
    # No free-form messages, submission hashes, hidden samples or native reports.
    result = {k:summary[k] for k in ("denominator","diagnostics","C0_counts","C4_counts",
                                     "C0_pass_rate","C4_pass_rate","repair_rate","regression_rate","costs")}
    result["score"] = round(summary["score"],2) if ranked else None
    if "score_scale" in summary:
        result["score_scale"] = summary["score_scale"]
    result["tasks"] = {}
    for task,group in summary["tasks"].items():
        row = {k:group[k] for k in ("denominator","C0_counts","C4_counts")}
        if ranked:
            row.update(score=round(group["score"],2),contribution=round(group["contribution"],2))
        result["tasks"][task] = row
    if ranked:
        result.update(C0_score=round(summary["C0_score"],2),C4_score=round(summary["C4_score"],2),
                      sensitivity={k:round(v,2) for k,v in summary["sensitivity"].items()})
    return result


def report(rows, review_rows, targets=None, attestations=None, *, commitment=None):
    """Replay the locked trials for 12 domains, with a separate previously unseen review split.

    rows and review_rows map blind system IDs to Model trajectory lists.
    targets, when supplied, must be the complete pre-admitted task lock.
    Supply the frozen batch plan's SHA-256 as commitment to bind the evidence
    and replay attestations to that batch. Callers authenticate the plan.
    The review split can block publication but never changes a primary score.
    For each independent replay supply a record with reviewer (distinct operator
    ID), evidence_sha256 and result_sha256 copied from that operator's replay.
    Hash fields deliberately exclude attestations and publication status.
    """
    require(isinstance(rows,dict) and rows and isinstance(review_rows,dict)
            and rows.keys()==review_rows.keys(), "blind system mismatch")
    require(all(isinstance(s,str) and s.strip() for s in rows), "missing blind system ID")
    if commitment is not None:
        require(isinstance(commitment,str) and re.fullmatch(r"[0-9a-fA-F]{64}",commitment),
                "invalid batch commitment")
        commitment = commitment.lower()
    if targets is not None:
        require(isinstance(targets,dict) and set(targets)==set(TASKS)
                and all(len(t["families"])>=4 for t in targets.values()),"incomplete target lock")
    systems, review, disagreements = {},{},[]
    for system in sorted(rows):
        systems[system] = _evaluate(rows[system],targets)
        review[system] = _evaluate(review_rows[system],targets)
        disagreements.extend(_compare(system,systems[system],review[system]))

    blockers = []
    single = any(s.get("profile") == "Model single" for s in systems.values())
    if single:
        blockers.append("SINGLE_TRIAL_SINGLE_ROUTE")
    blocked = any(s["status"]=="INFRA_ERROR" for s in (*systems.values(),*review.values()))
    if blocked:
        blockers.append("INFRA_ERROR")
    if targets is None:
        blockers.append("UNADMITTED_TARGETS")
    if commitment is None:
        blockers.append("MISSING_BATCH_COMMITMENT")
    if disagreements:
        blockers.append("REVIEW_DISAGREEMENT")
    dimensional = any(s.get("normalized") is False for s in systems.values())
    if dimensional:
        blockers.append("NO_CROSS_TASK_SCALE")
    if targets is not None and not blocked and not dimensional and not any(s["score"] for s in systems.values()):
        blockers.append("NO_SCORE_SIGNAL")

    comparisons, review_deltas, rank_reversals = [],{},[]
    if targets is not None and not blocked and not dimensional and not single:
        review_deltas, rank_reversals = _stability(systems,review)
        if rank_reversals:
            blockers.append("REVIEW_RANK_REVERSAL")
        for a,b in combinations(systems,2):
            comparisons.append(dict(left=a,right=b,**scoring.paired(systems[a],systems[b])))
    evidence = dict(rows=rows,review_rows=review_rows,targets=targets)
    if commitment is not None:
        evidence["commitment"] = commitment
    evidence_hash = _sha(evidence)
    core = dict(protocol=PROTOCOL,commitment=commitment,evidence_sha256=evidence_hash,
                systems=systems,review=review,review_deltas=review_deltas,
                rank_reversals=rank_reversals,disagreements=disagreements,comparisons=comparisons)
    result_hash = _sha(core)
    records = [] if attestations is None else attestations
    reviewers = _attest(records,evidence_hash,result_hash)
    if reviewers < 2:
        blockers.append("TWO_REPLAYS_REQUIRED")
    ranked = not blockers
    status = ("PASS" if ranked else "INFRA_ERROR" if blocked else "DIAGNOSTIC"
              if single or targets is None or dimensional or "NO_SCORE_SIGNAL" in blockers else "REVIEW_REQUIRED")
    ranking = []
    if ranked:
        ordered = sorted(systems,key=lambda k:-systems[k]["score"])
        for n,system in enumerate(ordered):
            value = systems[system]["score"]
            if not n or systems[ordered[n-1]]["score"]!=value:
                rank = n+1
            ranking.append(dict(rank=rank,system=system,score=round(value,2)))
    public = dict(protocol=PROTOCOL,status=status,ranked=ranked,blockers=blockers,ranking=ranking,
                  systems={k:_projection(s,ranked) for k,s in systems.items()},
                  review={k:_projection(s,False) for k,s in review.items()},
                  disagreement_count=len(disagreements),independent_replays=reviewers,
                  result_sha256=result_hash,comparisons=comparisons if ranked else [])
    return dict(core,status=status,ranked=ranked,blockers=blockers,ranking=ranking,public=public,
                result_sha256=result_hash,attestations=records)
